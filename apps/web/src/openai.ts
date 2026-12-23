import { blankDeclaration, type DeclarationDraft } from './key-endpoint'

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
export function regionNotice(region: OpenAiRegion): string {
  if (region.host === GLOBAL_HOST) {
    return "OpenAI doesn't promise a country for storing or processing these requests."
  }
  const setup = "The key's project has to be set up for this region at OpenAI."
  return region.processes
    ? `OpenAI stores and processes these requests in this region: ${region.name}. ${setup}`
    : `OpenAI stores this data in this region: ${region.name}. It may process requests in other countries. ${setup}`
}

/** What the OpenAI API tab holds beside the key and the fields every tab shares. */
export interface OpenAiDraft {
  host: string
  models: DeclarationDraft[]
}

export function blankOpenAiDraft(): OpenAiDraft {
  return { host: GLOBAL_HOST, models: [blankDeclaration('openAi')] }
}
