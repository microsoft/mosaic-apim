import type { ModelEndpoint } from '../types'
import { useBedrockKeys } from './useBedrockKeys'

export interface AwsListRole {
  pending: boolean
  error: Error | null
  /** The ARN of the role that renews the key now, or null if none does. */
  role: string | null
  reads: boolean
}

/**
 * The AWS role that renews a Bedrock endpoint's key, and whether reading AWS's list is on for it.
 * It's turned on for one role and one turning-on of renewal, so it doesn't count once either changes.
 */
export function useAwsListRole(endpoint: ModelEndpoint): AwsListRole {
  const bedrock = endpoint.provider === 'awsBedrock'
  const keys = useBedrockKeys(bedrock)
  const key = keys.data?.find(item => item.endpointId === endpoint.id)
  const role = key?.renewal === 'on' ? key.roleArn : null
  return {
    pending: bedrock && keys.isPending,
    error: bedrock && keys.isError ? keys.error : null,
    role,
    reads: role !== null && endpoint.modelList?.enabled === true && endpoint.modelList.roleArn === role
      && (endpoint.modelList.renewalId ?? null) === (key?.renewalId ?? null),
  }
}
