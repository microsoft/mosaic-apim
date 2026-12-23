import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useMosaicApi } from '../api'
import type { PublicCatalogStatus, PublicCatalogUpdates } from '../types'

/** Turn online price checks on or off, and run one. Neither changes a price. */
export function usePublicCatalogUpdates() {
  const api = useMosaicApi()
  const client = useQueryClient()
  const reload = () => client.invalidateQueries({ queryKey: ['pricing', 'catalog'] })
  function show(updates: PublicCatalogUpdates) {
    client.setQueriesData<PublicCatalogStatus>({ queryKey: ['pricing', 'catalog'] },
      (status) => status ? { ...status, updates } : status)
  }
  const online = useMutation({
    mutationFn: (enabled: boolean) => api.setPublicCatalogOnline(enabled),
    retry: false, onSuccess: show, onError: reload,
  })
  const check = useMutation({
    mutationFn: () => api.checkPublicCatalogUpdates(),
    retry: false,
    onSuccess: async (updates) => { show(updates); await reload() },
  })
  return { online, check }
}
