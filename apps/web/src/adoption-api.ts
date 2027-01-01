import type {
  Adoption, AdoptionPolicy, AdoptionPolicySave, AdoptionPreview, AdoptionRule, AdoptionSettings, AdoptionSettingsUpdate, AdoptionStatus,
} from './adoption'

type Request = <R>(path: string, options?: { method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'; body?: unknown }) => Promise<R>
export function adoptionApi(request: Request) {
  const path = (value: string) => `/api/v1/model-adoption${value}`
  const id = encodeURIComponent
  const decide = (adoptionId: string, action: string, body?: unknown) =>
    request<Adoption>(path(`/adoptions/${id(adoptionId)}/${action}`), { method: 'POST', body })
  return {
    getAdoptionSettings: () => request<AdoptionSettings>(path('/settings')),
    updateAdoptionSettings: (body: AdoptionSettingsUpdate) => request<AdoptionSettings>(path('/settings'), { method: 'PUT', body }),
    getAdoptionPolicy: (costCenterId: string) => request<AdoptionPolicy>(path(`/policies/${id(costCenterId)}`)),
    saveAdoptionPolicy: (costCenterId: string, body: AdoptionPolicySave) =>
      request<AdoptionPolicy>(path(`/policies/${id(costCenterId)}`), { method: 'PUT', body }),
    /** What these rules would do with today's models. Saves nothing. */
    previewAdoptionPolicy: (costCenterId: string, rules: AdoptionRule[], skip = 0) =>
      request<AdoptionPreview>(path(`/policies/${id(costCenterId)}/preview`), { method: 'POST', body: { rules, skip } }),
    /** The newest first, and 500 at most. `skip` goes past the newest ones. */
    listAdoptions: ({ status, costCenterId, skip = 0 }: { status: readonly AdoptionStatus[]; costCenterId?: string; skip?: number }) => {
      const query = new URLSearchParams(status.map((item) => ['status', item]))
      if (costCenterId) query.set('costCenterId', costCenterId)
      if (skip) query.set('skip', String(skip))
      return request<Adoption[]>(path(`/adoptions?${query}`))
    },
    checkAdoption: (adoptionId: string) => decide(adoptionId, 'check'),
    approveAdoption: (adoptionId: string, expectedDigest: string) => decide(adoptionId, 'approve', { expectedDigest }),
    dismissAdoption: (adoptionId: string) => decide(adoptionId, 'dismiss'),
  }
}
export type AdoptionApi = ReturnType<typeof adoptionApi>
