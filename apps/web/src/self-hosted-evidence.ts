import type { SelfHostedCheckState, SelfHostedEvidenceCreate, SelfHostedStage } from './types'

export const evidenceQueryKey = (gatewayId: string, runtimeId: string) =>
  ['self-hosted-evidence', gatewayId, runtimeId] as const

const stageLabels: Record<SelfHostedStage, string> = {
  closed: 'Attached closed', qualifying: 'Qualifying', open: 'Open to callers',
}
export const stageLabel = (stage?: SelfHostedStage | null) => stage ? stageLabels[stage] : 'Not applied'
export const confirmedCount = (items: SelfHostedCheckState[]) =>
  `${items.filter((item) => item.state === 'confirmed').length} of ${items.length} confirmed`

const FORMAT = 'mosaic-self-hosted-proof/1'
const MAX_BYTES = 64 * 1024

/** Read a verifier report. Only the fields MOSAIC records leave the browser; the server checks each one. */
export async function parseProofReport(file: File): Promise<SelfHostedEvidenceCreate> {
  if (file.size > MAX_BYTES) throw new Error('That file is too large to be a proof run report.')
  const bytes = await file.arrayBuffer()
  let report: Record<string, unknown>
  try {
    report = JSON.parse(new TextDecoder().decode(bytes)) as Record<string, unknown>
  } catch {
    throw new Error('That file is not a proof run report. Choose the JSON file the verifier wrote.')
  }
  if (report?.format !== FORMAT) {
    throw new Error('That file is not a proof run report. Choose the JSON file the verifier wrote.')
  }
  const digest = await crypto.subtle.digest('SHA-256', bytes)
  return {
    publicationId: report.publicationId,
    rulesRevision: report.rulesRevision,
    evidenceScope: report.evidenceScope,
    checkedAt: report.checkedAt,
    results: report.results,
    fence: report.fence,
    observedLimits: report.observedLimits,
    steps: report.steps,
    verifierVersion: report.verifierVersion,
    reportSha256: [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join(''),
  } as SelfHostedEvidenceCreate
}
