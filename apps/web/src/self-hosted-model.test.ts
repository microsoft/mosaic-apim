import { describe, expect, it } from 'vitest'
import { blankDeclaration, usesBackendKey, usesDeclaredModels } from './key-endpoint'
import {
  approvedAddress, blankSelfHostedDraft, protectionSummary, refusal, selfHostedRegistration,
  type SelfHostedDraft,
} from './self-hosted-model'
import type { ModelEndpoint } from './types'

const complete: SelfHostedDraft = {
  ...blankSelfHostedDraft(), runtimeId: 'runtime_1', environment: 'production',
  address: 'https://vllm.models.plant.internal:8443/v1', approved: true,
  secretUri: 'https://fictional.vault.azure.net/secrets/vllm',
}
const models = [{ ...blankDeclaration('openAiCompatible'), deploymentName: 'fictional/Chat', modelName: 'fictional/Chat' }]

describe('a self-hosted model server’s address', () => {
  it.each([
    ['https://vllm.models.plant.internal:8443/v1', 'vllm.models.plant.internal:8443'],
    ['https://VLLM.Plant.Internal', 'vllm.plant.internal:443'],
    [' https://10.20.0.15:8000/ ', '10.20.0.15:8000'],
    ['https://[fd12::5]:8443', '[fd12::5]:8443'],
  ])('approves %s as its exact host and port', (address, approved) => {
    expect(approvedAddress(address)).toBe(approved)
  })

  it.each([
    'http://vllm.plant.internal:8000', 'https://localhost:8000', 'https://127.0.0.1:8000', 'https://[::1]:8000',
    'https://169.254.169.254/v1', 'https://[fe80::1]', 'https://metadata.google.internal',
  ])('says why %s is never allowed', (address) => {
    expect(refusal(address)).toBeTruthy()
    expect(approvedAddress(address)).toBeNull()
  })

  it.each([
    '', 'vllm.plant.internal', 'https://', 'https://user:secret@vllm.plant.internal', 'https://vllm.plant.internal/v1?key=x',
    'https://*.plant.internal', 'https://vllm.plant.internal:08443', 'https://vllm.plant.internal#v1',
  ])('has nothing to approve in %j', (address) => {
    expect(approvedAddress(address)).toBeNull()
  })
})

describe('a self-hosted registration', () => {
  it('sends the approved address beside the endpoint, in the gateway’s environment', () => {
    expect(selfHostedRegistration(complete, ' Plant chat ', models)).toEqual({
      provider: 'openAiCompatible', compatibleChat: true,
      endpoint: 'https://vllm.models.plant.internal:8443/v1', name: 'Plant chat', environment: 'production',
      credentialSecretUri: 'https://fictional.vault.azure.net/secrets/vllm',
      selfHosted: {
        runtimeId: 'runtime_1', server: 'vllm', protection: 'apiKey',
        approvedAddress: 'vllm.models.plant.internal:8443',
      },
      deployments: [{ deploymentName: 'fictional/Chat', modelName: 'fictional/Chat', apiShape: 'openAiChat' }],
    })
  })

  it('never sends a key reference for a server that takes no key', () => {
    const sent = selfHostedRegistration({ ...complete, server: 'nim', protection: 'mutualTls', certificateId: ' plant-edge ' }, '', models)
    expect(sent?.selfHosted).toMatchObject({ protection: 'mutualTls', clientCertificateId: 'plant-edge' })
    expect(sent).not.toHaveProperty('credentialSecretUri')
    const network = selfHostedRegistration({ ...complete, server: 'nim', protection: 'networkBoundary', certificateId: 'left-over' }, '', models)
    expect(network?.selfHosted).not.toHaveProperty('clientCertificateId')
  })

  it.each([
    ['a gateway', { runtimeId: '' }], ['an environment', { environment: null }], ['approval', { approved: false }],
    ['a usable address', { address: 'http://vllm.plant.internal' }], ['a key', { secretUri: ' ' }],
    ['a certificate', { server: 'nim', protection: 'mutualTls' }],
  ] as const)('sends nothing without %s', (_, change) => {
    expect(selfHostedRegistration({ ...complete, ...change }, '', models)).toBeNull()
  })

  it('names how the gateway signs in', () => {
    expect(protectionSummary({ protection: 'apiKey' })).toBe('API key')
    expect(protectionSummary({ protection: 'mutualTls', clientCertificateId: 'plant-edge' })).toBe('No key · client certificate (plant-edge)')
  })

  it('declares its models whether or not the server takes a key', () => {
    const endpoint = { provider: 'openAiCompatible', compatibleChat: true, authMode: 'none', selfHosted: { server: 'nim' } } as ModelEndpoint
    expect(usesDeclaredModels(endpoint)).toBe(true)
    expect(usesBackendKey(endpoint)).toBe(false)
  })
})
