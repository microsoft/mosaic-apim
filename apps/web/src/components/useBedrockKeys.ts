import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useMosaicApi } from '../api'
import type { BedrockKey } from '../bedrock-keys'

export const BEDROCK_KEYS = ['bedrock-keys'] as const

/**
 * What makes one answer newer than another, the most telling first: the endpoint registered later,
 * then the record made later (none yet is the oldest), then the later save of it. When an answer was
 * given comes last, because one can be put together long after its record was read.
 */
function age(key: BedrockKey): (number | null)[] {
  return [
    key.registeredAt ? Date.parse(key.registeredAt) : null,
    key.recordedSince ? Date.parse(key.recordedSince) : 0,
    key.revision,
    Date.parse(key.checkedAt),
  ]
}

/**
 * Answers can arrive in another order than they were given. They're compared only by what both say:
 * the API release before this one doesn't send `registeredAt`, and can answer before or after this one.
 */
export function newer(had: BedrockKey | undefined, found: BedrockKey): BedrockKey {
  if (!had) return found
  const [before, after] = [age(had), age(found)]
  for (const [index, value] of before.entries()) {
    const other = after[index]
    if (value !== null && other !== null && value !== other) return value > other ? had : found
  }
  return found
}

/** Every Bedrock key's status, as MOSAIC last saw it. Asked for only where a Bedrock endpoint is shown. */
export function useBedrockKeys(enabled = true) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  return useQuery({
    enabled,
    queryKey: BEDROCK_KEYS,
    queryFn: async () => {
      const found = await api.listBedrockKeys()
      const had = queryClient.getQueryData<BedrockKey[]>(BEDROCK_KEYS)
      return found.map((item) => newer(had?.find((key) => key.endpointId === item.endpointId), item))
    },
    // MOSAIC follows a key it renews once a minute, and a gateway usually answers sooner than that.
    refetchInterval: (query) =>
      query.state.data?.some((key) => key.status === 'waitingForGateway') ? 15_000 : 60_000,
  })
}
