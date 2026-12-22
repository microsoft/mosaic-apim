import { describe, expect, it } from 'vitest'
import { bedrockRegion, isBedrockFipsHost, isGovCloudRegion } from './bedrock-cloud'

describe('where a Bedrock endpoint sends requests', () => {
  it('reads the region from the hosts MOSAIC reaches', () => {
    expect(bedrockRegion('https://bedrock-mantle.us-gov-west-1.api.aws')).toBe('us-gov-west-1')
    expect(bedrockRegion(' https://BEDROCK-RUNTIME.us-east-1.amazonaws.com./ ')).toBe('us-east-1')
  })

  it("doesn't guess a region", () => {
    expect(bedrockRegion('')).toBeNull()
    expect(bedrockRegion('https://bedrock-mantle.')).toBeNull()
    expect(bedrockRegion('https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com')).toBeNull()
    expect(bedrockRegion('https://bedrock-mantle.us-gov-west-1.api.aws.example.com')).toBeNull()
  })

  it('calls only us-gov regions GovCloud', () => {
    expect(isGovCloudRegion('us-gov-east-1')).toBe(true)
    expect(isGovCloudRegion('us-east-1')).toBe(false)
  })

  it('recognises FIPS hosts', () => {
    expect(isBedrockFipsHost('https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com')).toBe(true)
    expect(isBedrockFipsHost('https://bedrock-mantle-fips.us-gov-west-1.api.aws')).toBe(true)
    expect(isBedrockFipsHost('https://bedrock-runtime.us-gov-west-1.amazonaws.com')).toBe(false)
  })
})
