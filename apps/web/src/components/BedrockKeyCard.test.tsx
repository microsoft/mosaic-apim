import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { bedrockKey } from '../test/bedrock-key-fixtures'
import type { ModelEndpoint } from '../types'
import { BedrockKeyBadge, BedrockKeyCard } from './BedrockKeyCard'

const api = {
  listBedrockKeys: vi.fn(),
  lookAtBedrockKey: vi.fn(),
  refreshBedrockKey: vi.fn(),
  checkBedrockKey: vi.fn(),
  renewBedrockKey: vi.fn(),
  getBedrockKeyRoleSetup: vi.fn(),
  turnOnBedrockKeyRenewal: vi.fn(),
  turnOffBedrockKeyRenewal: vi.fn(),
  updateModelEndpoint: vi.fn(),
}
vi.mock('../api', () => ({ useMosaicApi: () => api, ApiError: class extends Error {} }))

const ROLE = 'arn:aws:iam::111122223333:role/mosaic-bedrock-keys'
const endpoint = {
  id: 'endpoint_bedrock', name: 'Bedrock US East', provider: 'awsBedrock', keyStoredByMosaic: true,
} as ModelEndpoint

const onMessage = vi.fn()

function show(target = endpoint) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <BedrockKeyBadge endpointId={target.id} fallback={<span>Not checked</span>} />
      <BedrockKeyCard endpoint={target} onMessage={onMessage} />
    </QueryClientProvider>,
  )
  return client
}

describe('BedrockKeyCard', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    // Still looking, unless a test says what the look finds.
    api.lookAtBedrockKey.mockReturnValue(new Promise(() => {}))
  })

  it('looks at the key when it opens, and asks nothing of a gateway', async () => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ status: 'notRead', renewal: 'off', roleArn: null, key: null, gateways: [], check: null })])
    let found: (key: unknown) => void = () => {}
    api.lookAtBedrockKey.mockReturnValue(new Promise((resolve) => { found = resolve }))
    show()
    expect(await screen.findByText('Looking at the key')).toBeVisible()
    // The list goes on showing what it did before MOSAIC read keys.
    expect(screen.getByText('Not checked')).toBeVisible()
    found(bedrockKey({ renewal: 'off', roleArn: null }))
    expect(await screen.findByText(/^This key works until/)).toBeVisible()
    expect(screen.getAllByText('Current')).toHaveLength(2)
    expect(api.lookAtBedrockKey).toHaveBeenCalledExactlyOnceWith('endpoint_bedrock')
    expect(api.refreshBedrockKey).not.toHaveBeenCalled()
  })

  it('shows what MOSAIC last saw when it cannot look now', async () => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ status: 'needsLook', renewal: 'ownSecret', roleArn: null })])
    api.lookAtBedrockKey.mockRejectedValue(new Error('down'))
    show()
    expect(await screen.findByText("MOSAIC couldn't look at this key now. This is what it last saw.")).toBeVisible()
    expect(screen.getByText("MOSAIC hasn't looked at this key lately.")).toBeVisible()
    expect(screen.getAllByText('Needs a look')).toHaveLength(2)
  })

  it('keeps what a look found when an older answer arrives after it', async () => {
    const before = bedrockKey({ status: 'needsLook', renewal: 'ownSecret', roleArn: null })
    api.listBedrockKeys.mockResolvedValue([before])
    api.lookAtBedrockKey.mockResolvedValue(
      bedrockKey({ renewal: 'ownSecret', roleArn: null, checkedAt: '2026-12-22T11:40:05Z' }),
    )
    const client = show()
    await waitFor(() => expect(screen.getAllByText('Current')).toHaveLength(2))
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    expect(api.listBedrockKeys).toHaveBeenCalledTimes(2)
    expect(screen.getAllByText('Current')).toHaveLength(2)
  })

  it('keeps the proofs folded away while the key is fine', async () => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey()])
    show()
    expect(await screen.findByText(/^This key works until/)).toBeVisible()
    expect(screen.getAllByText('Current')).toHaveLength(2)
    expect(screen.getByRole('switch', { name: 'Renew automatically' })).toBeChecked()
    const proofs = screen.getByRole('button', { name: 'How MOSAIC knows (5 of 5 confirmed)' })
    expect(proofs).toHaveAttribute('aria-expanded', 'false')
    await userEvent.setup().click(proofs)
    expect(screen.getAllByRole('img', { name: 'Confirmed' })).toHaveLength(5)
  })

  it('opens the proofs, says why and offers a retry when renewal fails', async () => {
    const failure = {
      step: 'signIn' as const, code: 'AccessDenied', message: 'AWS refused the sign-in.',
      remedy: 'Check the trust policy.', since: '2026-12-22T14:35:00Z',
      lastAttemptAt: '2026-12-22T16:50:00Z', attempts: 13, nextAttemptAt: '2026-12-22T17:05:00Z',
    }
    api.listBedrockKeys.mockResolvedValue([
      bedrockKey({ status: 'atRisk', failure, checkedAt: '2026-12-22T16:50:00Z' }),
    ])
    api.renewBedrockKey.mockResolvedValue({
      ...bedrockKey({ checkedAt: '2026-12-22T16:50:01Z' }), outcome: 'stored',
    })
    show()
    expect(await screen.findByText(/^Calls to AWS will fail after/)).toBeVisible()
    expect(screen.getByText('Check the trust policy.')).toBeVisible()
    expect(screen.getByRole('button', { name: /How MOSAIC knows/ })).toHaveAttribute('aria-expanded', 'true')
    await userEvent.setup().click(screen.getByRole('button', { name: 'Try again now' }))
    expect(api.renewBedrockKey).toHaveBeenCalledWith('endpoint_bedrock')
    expect(await screen.findByText(/^This key works until/)).toBeVisible()
  })

  it('turns renewal on only after a role is named, and says what that means first', async () => {
    const user = userEvent.setup()
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ renewal: 'off', roleArn: null })])
    api.turnOnBedrockKeyRenewal.mockResolvedValue(bedrockKey())
    api.getBedrockKeyRoleSetup.mockResolvedValue({
      issuer: 'https://sts.windows.net/tenant/', audience: 'aud', subject: 'sub',
      trustPolicy: '{"trust":1}', permissionsPolicy: '{"permissions":1}',
    })
    show()
    await user.click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Send each new key to AWS once/)).toBeVisible()
    expect(within(dialog).getByText(/on your AWS bill, until you remove/)).toBeVisible()
    expect(within(dialog).getByText('Not yet proven with a live AWS account')).toBeVisible()
    expect(api.getBedrockKeyRoleSetup).not.toHaveBeenCalled()

    await user.click(within(dialog).getByRole('button', { name: 'Turn on and make a key' }))
    expect(within(dialog).getByText(/^Enter a role ARN/)).toBeVisible()
    expect(api.turnOnBedrockKeyRenewal).not.toHaveBeenCalled()

    await user.type(within(dialog).getByLabelText(/^AWS role/), ROLE)
    await user.click(within(dialog).getByRole('button', { name: 'Policies to paste in AWS' }))
    expect(await within(dialog).findByText('{"trust":1}')).toBeVisible()
    expect(api.getBedrockKeyRoleSetup).toHaveBeenLastCalledWith('endpoint_bedrock', ROLE)

    await user.click(within(dialog).getByRole('button', { name: 'Turn on and make a key' }))
    expect(api.turnOnBedrockKeyRenewal).toHaveBeenCalledWith('endpoint_bedrock', ROLE)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('switch', { name: 'Renew automatically' })).toBeChecked()
  })

  it('takes the policies away when they can no longer be written', async () => {
    const user = userEvent.setup()
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ renewal: 'off', roleArn: null })])
    api.getBedrockKeyRoleSetup.mockResolvedValueOnce({
      issuer: 'https://sts.windows.net/tenant/', audience: 'aud', subject: 'sub',
      trustPolicy: '{"trust":1}', permissionsPolicy: '{"permissions":1}',
    })
    api.getBedrockKeyRoleSetup.mockRejectedValue(new Error('MOSAIC_AWS_FEDERATION_AUDIENCE is not set.'))
    show()
    await user.click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    const dialog = await screen.findByRole('dialog')
    const policies = within(dialog).getByRole('button', { name: 'Policies to paste in AWS' })
    await user.click(policies)
    expect(await within(dialog).findByText('{"trust":1}')).toBeVisible()

    await user.click(policies)
    await user.click(policies)
    expect(await within(dialog).findByText('MOSAIC_AWS_FEDERATION_AUDIENCE is not set.')).toBeVisible()
    expect(within(dialog).queryByText('{"trust":1}')).not.toBeInTheDocument()
    expect(within(dialog).queryByText('{"permissions":1}')).not.toBeInTheDocument()
    expect(within(dialog).queryByText(/First add an identity provider/)).not.toBeInTheDocument()
  })

  it('keeps the dialog open and says why when the role does not work', async () => {
    const user = userEvent.setup()
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ renewal: 'off', roleArn: null })])
    api.turnOnBedrockKeyRenewal.mockRejectedValue(new Error('AWS refused. Nothing was changed.'))
    show()
    await user.click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    const dialog = await screen.findByRole('dialog')
    await user.type(within(dialog).getByLabelText(/^AWS role/), ROLE)
    await user.click(within(dialog).getByRole('button', { name: 'Turn on and make a key' }))
    expect(await within(dialog).findByText("MOSAIC couldn't confirm that renewal is on")).toBeVisible()
    expect(within(dialog).getByText('AWS refused. Nothing was changed.')).toBeVisible()
  })

  it('never says renewal is off when the answer was lost and it is on', async () => {
    const user = userEvent.setup()
    api.listBedrockKeys.mockResolvedValueOnce([bedrockKey({ renewal: 'off', roleArn: null })])
    api.listBedrockKeys.mockResolvedValue([bedrockKey()])
    api.turnOnBedrockKeyRenewal.mockRejectedValue(new Error('The connection was lost.'))
    show()
    await user.click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    const dialog = await screen.findByRole('dialog')
    await user.type(within(dialog).getByLabelText(/^AWS role/), ROLE)
    await user.click(within(dialog).getByRole('button', { name: 'Turn on and make a key' }))
    expect(await within(dialog).findByText('The connection was lost.')).toBeVisible()
    expect(within(dialog).queryByText(/still off/)).not.toBeInTheDocument()
    // The card behind it looks again, and shows what is.
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: 'Renew automatically', hidden: true })).toBeChecked())
  })

  it.each([
    ['asked', { requestedAt: '2026-12-22T11:40:00Z' }, 'Ask the gateway again', 'MOSAIC looked at the key and asked the gateway to read it. No read is confirmed yet.'],
    ['not asked', { requestedAt: null, requestError: 'no' }, 'Ask the gateway to read it', "MOSAIC looked at the key, but couldn't ask every gateway to read it."],
    ['fixed to a version', { fixedVersion: true }, 'Ask the gateway again', "MOSAIC looked at the key. It can't reach a gateway until what's published there is applied again."],
  ])('says only what happened when a gateway was %s', async (_, gateway, button, said) => {
    const waiting = bedrockKey({
      status: 'waitingForGateway',
      gateways: [{ ...bedrockKey().gateways[0], readSinceStored: false, lastReadAt: null, ...gateway }],
    })
    api.listBedrockKeys.mockResolvedValue([waiting])
    api.refreshBedrockKey.mockResolvedValue(waiting)
    show()
    await userEvent.setup().click(await screen.findByRole('button', { name: button }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(said))
  })

  it('keeps a confirmed change when an answer read before it arrives after it', async () => {
    const on = bedrockKey({ revision: 4 })
    api.listBedrockKeys.mockResolvedValueOnce([on])
    api.turnOffBedrockKeyRenewal.mockResolvedValue(
      bedrockKey({ revision: 5, renewal: 'off', roleArn: null, checkedAt: '2026-12-22T11:40:01Z' }),
    )
    const client = show()
    const renews = await screen.findByRole('switch', { name: 'Renew automatically' })
    let arrive: (keys: unknown[]) => void = () => {}
    api.listBedrockKeys.mockReturnValue(new Promise((resolve) => { arrive = resolve }))
    const loading = client.refetchQueries({ queryKey: ['bedrock-keys'] })
    await userEvent.setup().click(renews)
    await waitFor(() => expect(renews).not.toBeChecked())
    // It read the record before the change, and was put together after it.
    arrive([{ ...on, checkedAt: '2026-12-22T11:40:09Z' }])
    await loading
    // What the page is drawn from next, so this doesn't pass by looking too early.
    expect(client.getQueryData(['bedrock-keys'])).toMatchObject([{ renewal: 'off', revision: 5 }])
    await waitFor(() => expect(screen.getByText(/^Nobody renews it automatically/)).toBeVisible())
    expect(renews).not.toBeChecked()
  })

  it.each([
    ['before its first look', null, 0],
    ['after its first look', '2026-12-22T11:30:00Z', 1],
  ])('shows an endpoint that was removed and registered again, %s', async (_when, recordedSince, revision) => {
    api.listBedrockKeys.mockResolvedValueOnce([bedrockKey({ revision: 9 })])
    const client = show()
    expect(await screen.findByRole('switch', { name: 'Renew automatically' })).toBeChecked()
    const again = bedrockKey({
      registeredAt: '2026-12-22T11:25:00Z', recordedSince, revision, renewal: 'off', roleArn: null, checkedAt: '2026-12-22T11:41:00Z',
    })
    api.listBedrockKeys.mockResolvedValue([again])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    expect(client.getQueryData(['bedrock-keys'])).toEqual([again])
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Renew automatically' })).not.toBeChecked())
  })

  it('never goes back to the record of an endpoint that was removed', async () => {
    const again = bedrockKey({
      registeredAt: '2026-12-22T11:25:00Z', recordedSince: '2026-12-22T11:30:00Z', renewal: 'off', roleArn: null,
    })
    api.listBedrockKeys.mockResolvedValueOnce([again])
    const client = show()
    await screen.findByRole('switch', { name: 'Renew automatically' })
    // Read before the endpoint was removed, and put together after it was registered again.
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ revision: 9, checkedAt: '2026-12-22T11:41:00Z' })])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    expect(client.getQueryData(['bedrock-keys'])).toEqual([again])
  })

  // The API release before this one doesn't send registeredAt. The console can be newer than the API
  // while an update rolls out, and an open page stays newer after a rollback.
  it.each([
    ['keeps a later save', 'both answers', { revision: 5 }, { revision: 4 }, 'had'],
    ['takes a later save', 'both answers', { revision: 4 }, { revision: 5 }, 'found'],
    ['keeps a later save', 'the second answer', { revision: 5 }, { revision: 4 }, 'had'],
    ['takes a later save', 'the second answer', { revision: 4 }, { revision: 5 }, 'found'],
    ['keeps a later save', 'the first answer', { revision: 5 }, { revision: 4 }, 'had'],
  ] as const)('%s when %s came from the API release before', async (_, from, first, second, shown) => {
    const older = { registeredAt: undefined }
    const had = { ...bedrockKey(first), ...(from === 'the second answer' ? {} : older) }
    const found = {
      ...bedrockKey({ ...second, checkedAt: '2026-12-22T11:41:00Z' }), ...(from === 'the first answer' ? {} : older),
    }
    api.listBedrockKeys.mockResolvedValueOnce([had])
    const client = show()
    await screen.findByRole('switch', { name: 'Renew automatically' })
    api.listBedrockKeys.mockResolvedValue([found])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    expect(client.getQueryData(['bedrock-keys'])).toEqual([shown === 'had' ? had : found])
  })

  it('keeps the first look when an answer from before it arrives after it', async () => {
    const unseen = bedrockKey({
      status: 'notRead', recordedSince: null, revision: 0, renewal: 'off', roleArn: null, key: null, gateways: [], check: null,
    })
    const seen = bedrockKey({ checkedAt: '2026-12-22T11:40:01Z' })
    api.listBedrockKeys.mockResolvedValueOnce([unseen])
    api.lookAtBedrockKey.mockResolvedValue(seen)
    const client = show()
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Renew automatically' })).toBeChecked())
    api.listBedrockKeys.mockResolvedValue([{ ...unseen, checkedAt: '2026-12-22T11:40:09Z' }])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    expect(client.getQueryData(['bedrock-keys'])).toEqual([seen])
  })

  it('never says that renewal is off beside a newer view where it is on', async () => {
    const on = bedrockKey({ revision: 4 })
    api.listBedrockKeys.mockResolvedValueOnce([on])
    let answer: (key: unknown) => void = () => {}
    api.turnOffBedrockKeyRenewal.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const client = show()
    await userEvent.setup().click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    // Someone turned it on again before this answer arrived.
    api.listBedrockKeys.mockResolvedValue([{ ...on, revision: 6 }])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    answer(bedrockKey({ revision: 5, renewal: 'off', roleArn: null }))
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Renew automatically' })).toBeEnabled())
    expect(screen.getByRole('switch', { name: 'Renew automatically' })).toBeChecked()
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
  })

  it('stops saying that renewal is off once someone turns it on', async () => {
    api.listBedrockKeys.mockResolvedValueOnce([bedrockKey({ revision: 4 })])
    api.turnOffBedrockKeyRenewal.mockResolvedValue(bedrockKey({ revision: 5, renewal: 'off', roleArn: null }))
    const client = show()
    await userEvent.setup().click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/^Automatic renewal is off/))
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ revision: 6 })])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    await waitFor(() => expect(screen.getByRole('status')).toBeEmptyDOMElement())
  })

  it('stops saying that no read is confirmed once one is', async () => {
    const waiting = bedrockKey({
      status: 'waitingForGateway',
      gateways: [{ ...bedrockKey().gateways[0], readSinceStored: false, lastReadAt: null }],
    })
    api.listBedrockKeys.mockResolvedValueOnce([waiting])
    api.refreshBedrockKey.mockResolvedValue({ ...waiting, revision: 2 })
    const client = show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Ask the gateway again' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/No read is confirmed yet\.$/))
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ revision: 3 })])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    await waitFor(() => expect(screen.getByRole('status')).toBeEmptyDOMElement())
  })

  it.each([
    ['one of two gateways has read it', { gateways: 'one read' }],
    ['Key Vault can no longer be seen', { observeError: "MOSAIC couldn't reach Key Vault." }],
  ] as const)('stops saying what a refresh came to once %s', async (_, change) => {
    const owing = { ...bedrockKey().gateways[0], readSinceStored: false, lastReadAt: null }
    const other = { ...owing, gatewayId: 'gateway_2', gatewayName: 'Fabrikam AI Gateway' }
    const waiting = bedrockKey({ status: 'waitingForGateway', gateways: [owing, other] })
    api.listBedrockKeys.mockResolvedValueOnce([waiting])
    api.refreshBedrockKey.mockResolvedValue({ ...waiting, revision: 2 })
    const client = show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Ask the gateway again' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/No read is confirmed yet\.$/))
    api.listBedrockKeys.mockResolvedValue([{
      ...waiting, revision: 3,
      ...('gateways' in change ? { gateways: [bedrockKey().gateways[0], other] } : change),
    }])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    await waitFor(() => expect(screen.getByRole('status')).toBeEmptyDOMElement())
  })

  it('forgets that it made a key when another one stored in the same second takes its place', async () => {
    const undated = { ...bedrockKey().key!, expiresAt: null, expirySource: null }
    const made = bedrockKey({ status: 'expiryUnknown', key: undated, keySerial: 2, revision: 2 })
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ status: 'expiryUnknown', key: undated })])
    api.renewBedrockKey.mockResolvedValue({ ...made, outcome: 'stored' })
    const client = show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Make a new key' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('MOSAIC made and stored a new key.'))
    api.listBedrockKeys.mockResolvedValue([{ ...made, keySerial: 3, revision: 3 }])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    await waitFor(() => expect(screen.getByRole('status')).toBeEmptyDOMElement())
  })

  it('still says what AWS answered when a newer view has the same answer', async () => {
    const check = { answer: 'accepted' as const, checkedAt: '2026-12-22T11:40:00Z', statusCode: 200 }
    api.listBedrockKeys.mockResolvedValueOnce([bedrockKey({ revision: 4 })])
    let answer: (key: unknown) => void = () => {}
    api.checkBedrockKey.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const client = show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Check key' }))
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ revision: 6, check })])
    await client.refetchQueries({ queryKey: ['bedrock-keys'] })
    answer(bedrockKey({ revision: 5, check }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('AWS accepted the key.'))
  })

  it('turns renewal off from the same switch', async () => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey()])
    api.turnOffBedrockKeyRenewal.mockResolvedValue(bedrockKey({ renewal: 'off', roleArn: null }))
    show()
    await userEvent.setup().click(await screen.findByRole('switch', { name: 'Renew automatically' }))
    expect(api.turnOffBedrockKeyRenewal).toHaveBeenCalledWith('endpoint_bedrock')
    expect(await screen.findByText(/^Nobody renews it automatically\. Paste a new key between/)).toBeVisible()
    // About the setting only. How the key is stays with the status above.
    expect(screen.getByRole('status')).toHaveTextContent(/^Automatic renewal is off\. The key in use stays\.$/)
  })

  it.each([
    ['government', /never holds a key kept in Azure Government/],
    ['ownSecret', /a Key Vault secret you manage/],
  ] as const)('explains why renewal is not available for %s', async (renewal, reason) => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ renewal, roleArn: null })])
    show({ ...endpoint, keyStoredByMosaic: false })
    expect(await screen.findByRole('switch', { name: 'Renew automatically' })).toBeDisabled()
    expect(screen.getByText(reason)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Replace API key' })).not.toBeInTheDocument()
  })

  it('keeps the replace dialog open when the status arrives behind it', async () => {
    const user = userEvent.setup()
    let arrive: (keys: unknown[]) => void = () => {}
    api.listBedrockKeys.mockReturnValue(new Promise((resolve) => { arrive = resolve }))
    show()
    await user.click(screen.getByRole('button', { name: 'Replace API key' }))
    await user.type(within(await screen.findByRole('dialog')).getByLabelText(/^New Bedrock API key/), 'half-typed')
    arrive([bedrockKey()])
    await waitFor(() => expect(screen.getAllByText('Current')).toHaveLength(2))
    expect(within(screen.getByRole('dialog')).getByLabelText(/^New Bedrock API key/)).toHaveValue('half-typed')
  })

  it.each([
    ['accepted', 'AWS accepted the key.'],
    ['refused', 'AWS refused the key.'],
    ['noAnswer', 'AWS gave no answer about the key. Try again in a few minutes.'],
  ] as const)('says beside the button that a check was %s', async (answer, said) => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ check: null })])
    api.checkBedrockKey.mockResolvedValue(bedrockKey({
      check: { answer, checkedAt: '2026-12-22T11:40:00Z', statusCode: 200 },
    }))
    show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Check key' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(said))
    // The time left changes every minute, so it stays out of what's read aloud.
    expect(screen.getByRole('status')).not.toHaveTextContent(/\d/)
  })

  it.each([
    ['stored', 'MOSAIC made and stored a new key.'],
    ['failed', 'No new key is in place yet. What went wrong is above.'],
    ['overtaken', 'MOSAIC stopped, because someone may have changed this key or its renewal meanwhile. Check the status above.'],
  ] as const)('says what came of asking for a new key when it was %s', async (outcome, said) => {
    const undated = { ...bedrockKey().key!, origin: 'pasted' as const, expiresAt: null, expirySource: null }
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ status: 'expiryUnknown', key: undated })])
    // Nothing in the key itself tells an overtaken request from one that worked.
    api.renewBedrockKey.mockResolvedValue({ ...bedrockKey({ status: 'expiryUnknown', key: undated }), outcome })
    show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Make a new key' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(said))
  })

  it('forgets what AWS said about a key once another one replaces it', async () => {
    const user = userEvent.setup()
    const newer = bedrockKey({
      keySerial: 2, check: null, key: { ...bedrockKey().key!, origin: 'pasted', storedAt: '2026-12-22T11:39:00Z' },
    })
    api.listBedrockKeys.mockResolvedValue([bedrockKey()])
    api.checkBedrockKey.mockResolvedValue(bedrockKey())
    api.updateModelEndpoint.mockImplementation(async () => {
      api.listBedrockKeys.mockResolvedValue([newer])
      return { ...endpoint, status: 'pending', access: { evaluation: 'notEvaluated' } }
    })
    show()
    await user.click(await screen.findByRole('button', { name: 'Check key' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('AWS accepted the key.'))

    await user.click(screen.getByRole('button', { name: 'Replace API key' }))
    const dialog = await screen.findByRole('dialog')
    await user.type(within(dialog).getByLabelText(/^New Bedrock API key/), 'a-fictional-key-0001')
    await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/^Stored the new key for/))
    expect(screen.getByRole('status')).not.toHaveTextContent(/AWS accepted/)
  })

  it('forgets what AWS said when a key stored in the same second takes its place', async () => {
    api.listBedrockKeys.mockResolvedValue([bedrockKey()])
    api.checkBedrockKey.mockResolvedValue(bedrockKey())
    const client = show()
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Check key' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('AWS accepted the key.'))
    // Another administrator's key: the same time in Key Vault, and AWS hasn't been asked about it.
    api.listBedrockKeys.mockResolvedValue([bedrockKey({ check: null })])
    await client.invalidateQueries({ queryKey: ['bedrock-keys'] })
    await waitFor(() => expect(screen.getByRole('status')).toBeEmptyDOMElement())
  })

  it('still lets someone replace the key when its status cannot be loaded', async () => {
    api.listBedrockKeys.mockRejectedValue(new Error('down'))
    show()
    expect(await screen.findByText("MOSAIC couldn't load this key's status")).toBeVisible()
    expect(screen.getByRole('button', { name: 'Replace API key' })).toBeEnabled()
    expect(screen.getByText('Not checked')).toBeVisible()
  })
})
