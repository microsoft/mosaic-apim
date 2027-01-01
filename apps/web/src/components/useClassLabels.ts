import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { useMosaicApi } from '../api'

/** What each class is called now. */
export function useClassLabels() {
  const api = useMosaicApi()
  const classes = useQuery({ queryKey: ['model-classes'], queryFn: () => api.getModelClasses() })
  const labels = useMemo(() => new Map((classes.data?.classes ?? []).map((item) => [item.key, item.label])), [classes.data])
  return { labels, pending: classes.isPending, error: classes.data ? null : classes.error }
}
