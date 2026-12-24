import type { ModelEndpoint } from './types'

const REGIONAL_HOST = /^bedrock-(?:runtime|mantle)\.([a-z0-9-]+)\.(?:amazonaws\.com|api\.aws)$/
const FIPS_HOST = /^bedrock-[a-z]+-fips\./

export const BEDROCK_FIPS_REASON =
  "MOSAIC doesn't use Bedrock's FIPS hosts. AWS documents the Anthropic Messages API only on " +
  "bedrock-runtime and bedrock-mantle, and doesn't say whether a FIPS host serves it."

export function hostOf(url: string): string {
  try {
    return new URL(url.trim()).hostname.toLowerCase().replace(/\.$/, '')
  } catch {
    return ''
  }
}

/** The AWS region a Bedrock URL calls, or null when it doesn't say one yet. */
export function bedrockRegion(url: string): string | null {
  return REGIONAL_HOST.exec(hostOf(url))?.[1] ?? null
}

export function isGovCloudRegion(region: string): boolean {
  return region.startsWith('us-gov-')
}

/** Whether a URL is on a Bedrock FIPS host, which the API refuses with a reason of its own. */
export function isBedrockFipsHost(url: string): boolean {
  return FIPS_HOST.test(hostOf(url))
}

/** Whether only Azure Government gateways call this Bedrock endpoint. */
export function isGovernmentBedrock(endpoint: ModelEndpoint): boolean {
  return endpoint.provider === 'awsBedrock' && endpoint.azureCloud === 'government'
}
