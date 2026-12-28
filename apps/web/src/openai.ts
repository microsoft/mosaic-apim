import { currentTicks, entraAudienceProblem } from './covered-gateways'
import { blankDeclaration, type DeclarationDraft } from './key-endpoint'
import type { Gateway, OpenAiCoveredGateway, OpenAiFederation } from './types'

/** An address OpenAI serves its API at, and whether it also processes requests in that region. */
export interface OpenAiRegion {
  host: string
  name: string
  processes: boolean
}

const GLOBAL_HOST = 'api.openai.com'

/**
 * OpenAI's hosts, in the order to offer them. The API takes only these, from OpenAI's data residency
 * guide as read on 22 December 2026 (`OPENAI_HOSTS` in `integrations/openai_api.py`).
 */
export const OPENAI_REGIONS: OpenAiRegion[] = [
  { host: GLOBAL_HOST, name: 'Global', processes: false },
  { host: 'us.api.openai.com', name: 'United States', processes: true },
  { host: 'eu.api.openai.com', name: 'Europe', processes: true },
  { host: 'au.api.openai.com', name: 'Australia', processes: true },
  { host: 'in.api.openai.com', name: 'India', processes: true },
  { host: 'jp.api.openai.com', name: 'Japan', processes: true },
  { host: 'ae.api.openai.com', name: 'United Arab Emirates', processes: true },
  { host: 'ca.api.openai.com', name: 'Canada', processes: false },
  { host: 'sg.api.openai.com', name: 'Singapore', processes: false },
  { host: 'kr.api.openai.com', name: 'South Korea', processes: false },
  { host: 'gb.api.openai.com', name: 'United Kingdom', processes: false },
]

/** Whether a URL is on one of the OpenAI API's own hosts. */
export function isOpenAiHost(url: string): boolean {
  try {
    const host = new URL(url.trim()).hostname.toLowerCase().replace(/\.$/, '')
    return OPENAI_REGIONS.some((region) => region.host === host)
  } catch {
    return false
  }
}

export function openAiRegion(host: string): OpenAiRegion {
  return OPENAI_REGIONS.find((region) => region.host === host) ?? OPENAI_REGIONS[0]
}

/** How a region reads in the list, with what it doesn't promise beside its name. */
export function regionLabel(region: OpenAiRegion): string {
  if (region.host === GLOBAL_HOST) return 'Global (no region promised)'
  return region.processes ? region.name : `${region.name} (storage only)`
}

/** Where OpenAI keeps and processes what this address is sent, as OpenAI describes it. */
export function regionNotice(region: OpenAiRegion, keyless = false): string {
  if (region.host === GLOBAL_HOST) {
    return "OpenAI doesn't promise a country for storing or processing these requests."
  }
  const setup = keyless
    ? "The service account's project has to be set up for this region at OpenAI. OpenAI's pages " +
      "don't say whether signing in without a key works with a regional address."
    : "The key's project has to be set up for this region at OpenAI."
  return region.processes
    ? `OpenAI stores and processes these requests in this region: ${region.name}. ${setup}`
    : `OpenAI stores this data in this region: ${region.name}. It may process requests in other countries. ${setup}`
}

/** What the OpenAI API tab holds beside the key and the fields every tab shares. */
export interface OpenAiDraft {
  host: string
  models: DeclarationDraft[]
  keyless: boolean
  signIn: OpenAiSignInDraft
}

export function blankOpenAiDraft(): OpenAiDraft {
  return {
    host: GLOBAL_HOST,
    models: [blankDeclaration('openAi')],
    keyless: false,
    signIn: { identityProviderId: '', entraAudience: '', gateways: [] },
  }
}

/** What a sign-in without a key needs. The IDs come from the customer's organization at OpenAI. */
export interface OpenAiSignInDraft {
  identityProviderId: string
  entraAudience: string
  /** Each with the ID of its own service account, which is empty until it's typed. */
  gateways: OpenAiCoveredGateway[]
}

// OpenAI's pages show IDs that start with wip_ and svc_acct_, and document no format. The API takes
// the same characters (`OPENAI_ID_PATTERN` in `domain.py`).
const isOpenAiId = (value: string) => /^[A-Za-z0-9_.:-]{1,128}$/.test(value.trim())

/** What's wrong with a gateway's service account ID, if anything. */
export function serviceAccountProblem(serviceAccountId: string): string | undefined {
  return isOpenAiId(serviceAccountId)
    ? undefined
    : 'Enter the service account ID as OpenAI shows it, like svc_acct_example.'
}

/** What's wrong with each field, in words that say how a right one looks. */
export function openAiSignInProblems(
  draft: OpenAiSignInDraft,
): Partial<Record<'identityProviderId' | 'entraAudience', string>> {
  const audience = entraAudienceProblem(draft.entraAudience)
  return {
    ...(isOpenAiId(draft.identityProviderId)
      ? {}
      : { identityProviderId: 'Enter the identity provider ID as OpenAI shows it, like wip_example.' }),
    ...(audience ? { entraAudience: audience } : {}),
  }
}

/**
 * The draft as the API takes it, or null while something in it is missing or wrong. The list can be
 * read again while the form is open, so only ticks that still show are checked and sent.
 */
export function toOpenAiFederation(
  draft: OpenAiSignInDraft, gateways: Gateway[],
): OpenAiFederation | null {
  const ticked = currentTicks(draft.gateways, gateways)
  if (Object.keys(openAiSignInProblems(draft)).length > 0
    || ticked.some((item) => serviceAccountProblem(item.serviceAccountId))) return null
  return {
    identityProviderId: draft.identityProviderId.trim(),
    entraAudience: draft.entraAudience.trim(),
    gateways: ticked.map((item) => ({ ...item, serviceAccountId: item.serviceAccountId.trim() })),
  }
}

/** The ticked gateways that name one service account together, a list for each such account. */
export function sharedServiceAccounts(ticked: OpenAiCoveredGateway[]): OpenAiCoveredGateway[][] {
  const accounts = new Map<string, OpenAiCoveredGateway[]>()
  for (const item of ticked) {
    const account = item.serviceAccountId.trim()
    if (account) accounts.set(account, [...accounts.get(account) ?? [], item])
  }
  return [...accounts.values()].filter((items) => items.length > 1)
}
