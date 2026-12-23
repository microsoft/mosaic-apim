import { toDeclarations, type DeclarationDraft } from './key-endpoint'
import type {
  BackendProtection, ModelEndpoint, PrivateBackend, SelfHostedModelCreate, SelfHostedServer,
} from './types'

export const SERVER_LABELS: Record<SelfHostedServer, string> = { vllm: 'vLLM', nim: 'NVIDIA NIM' }

/** What stops anyone but the gateway from using the server, in a few words. */
export const PROTECTION_LABELS: Record<BackendProtection, string> = {
  apiKey: 'API key',
  mutualTls: 'No key · client certificate',
  networkBoundary: 'No key · network only',
}

/** What the Self-hosted tab holds until it's registered. */
export interface SelfHostedDraft {
  runtimeId: string
  /** The gateway service's environment. The server's always matches it. */
  environment: string | null
  server: SelfHostedServer
  address: string
  approved: boolean
  protection: BackendProtection
  certificateId: string
  secretUri: string
}

export function blankSelfHostedDraft(): SelfHostedDraft {
  return {
    runtimeId: '', environment: null, server: 'vllm', address: '', approved: false,
    protection: 'apiKey', certificateId: '', secretUri: '',
  }
}

const ADDRESS = /^https:\/\/((?:\[[0-9a-f:]+\]|[a-z0-9.-]+))(?::([1-9]\d{0,4}))?(?:\/[a-z0-9._~/-]*)?$/i

/** The exact host and port being approved, as the API writes it, or null if the address isn't one. */
export function approvedAddress(address: string): string | null {
  const match = ADDRESS.exec(address.trim())
  return match && !refusal(address) ? `${match[1].toLowerCase()}:${match[2] ?? '443'}` : null
}

/**
 * Why an address can never be approved, as soon as that's plain from the text. The API decides:
 * it checks many more spellings, and refuses anything this lets through that it shouldn't.
 */
export function refusal(address: string): string | null {
  const value = address.trim().toLowerCase()
  if (value.startsWith('http://')) return 'The address must use HTTPS.'
  if (/^https:\/\/(?:localhost|127\.|\[::1\])/.test(value)) return 'A loopback address is never allowed.'
  if (/^https:\/\/(?:169\.254\.|\[fe80:|metadata[.:/]|metadata$)/.test(value)) {
    return 'Link-local and metadata addresses are never allowed.'
  }
  return null
}

/** The registration to send, or null while something the form marks as needed is missing. */
export function selfHostedRegistration(draft: SelfHostedDraft, name: string, models: DeclarationDraft[]) {
  const approved = approvedAddress(draft.address)
  const keyed = draft.protection === 'apiKey'
  if (!draft.runtimeId || !draft.environment || !approved || !draft.approved
    || (keyed && !draft.secretUri.trim())
    || (draft.protection === 'mutualTls' && !draft.certificateId.trim())) return null
  const selfHosted: SelfHostedModelCreate = {
    runtimeId: draft.runtimeId, server: draft.server, protection: draft.protection,
    approvedAddress: approved,
    ...(draft.protection === 'mutualTls' ? { clientCertificateId: draft.certificateId.trim() } : {}),
  }
  return {
    provider: 'openAiCompatible' as const,
    compatibleChat: true,
    endpoint: draft.address.trim(),
    selfHosted,
    ...(keyed ? { credentialSecretUri: draft.secretUri.trim() } : {}),
    name: name.trim() || undefined,
    environment: draft.environment,
    deployments: toDeclarations(models, 'openAiCompatible'),
  }
}

/** How the gateway signs in to a server, with the certificate's name when it presents one. */
export function protectionSummary(value: Pick<PrivateBackend, 'protection' | 'clientCertificateId'>): string {
  const label = PROTECTION_LABELS[value.protection]
  return value.clientCertificateId ? `${label} (${value.clientCertificateId})` : label
}

export function modelServersOn(endpoints: ModelEndpoint[] | undefined, runtimeId: string): ModelEndpoint[] {
  return (endpoints ?? []).filter((endpoint) => endpoint.selfHosted?.runtimeId === runtimeId)
}
