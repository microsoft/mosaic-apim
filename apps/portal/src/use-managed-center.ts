import { useMsal } from '@azure/msal-react'
import { useQuery } from '@tanstack/react-query'
import { useParams } from 'react-router-dom'
import { usePortalApi } from './api'
import { scopesKey } from './approvals'

/** The caller's assigned centers, and the one the address names. */
export function useManagedCenter() {
  const api = usePortalApi()
  const { accounts } = useMsal()
  const account = accounts[0]?.homeAccountId
  const { centerId } = useParams()
  const scopes = useQuery({ queryKey: [...scopesKey, account], queryFn: api.listReviewCenters, retry: false })
  return { account, centerId, scopes, scope: scopes.data?.find((item) => item.center.id === centerId) }
}
