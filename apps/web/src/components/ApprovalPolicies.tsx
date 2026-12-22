import { AnnounceProvider, Badge, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Text, Title3, useAnnounce, useRestoreFocusTarget } from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLayoutEffect, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import type { ApprovalPolicy } from '../admin-types'
import { describeAnswers, describeGrant, describeScope, describeTiming } from '../approval-policy'
import { environmentLabel, useEnvironmentCatalog } from '../environments'
import { ApprovalPolicyEditor, type PolicyResource } from './ApprovalPolicyEditor'
import { ErrorState, Loading } from './AsyncState'
import { ResourceWorkbench } from './ResourceWorkbench'
import { useWorkbenchLocation } from './useWorkbenchLocation'
import { completeWorkspaceNavigation } from './WorkspaceLeaveGuard'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { useFocusAwareAnnounce } from './useFocusAwareAnnounce'
import styles from './AdminGovernance.module.css'

export function ApprovalPolicies({ resources = [] }: { resources?: PolicyResource[] }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const workbench = useWorkbenchLocation({ section: 'approvalPolicies' })
  const policies = useQuery({ queryKey: ['approval-policies'], queryFn: () => api.listApprovalPolicies(), retry: false })
  const evaluator = useQuery({ queryKey: ['approval-evaluator'], queryFn: () => api.getApprovalEvaluator(), retry: false })
  const [deleting, setDeleting] = useState<ApprovalPolicy | null>(null)
  const [confirmResume, setConfirmResume] = useState(false)
  const removeSurface = useRef<HTMLDivElement>(null)
  const resumeSurface = useRef<HTMLDivElement>(null)
  const removeOutcome = useRef<HTMLDivElement>(null)
  const resumeOutcome = useRef<HTMLDivElement>(null)
  const focusFallback = useRef<HTMLElement>(null)
  const restoreFocus = useRestoreFocusTarget()
  const { announce } = useAnnounce()
  const removeMotion = useDialogFocusReturn({ open: Boolean(deleting), surfaceRef: removeSurface, fallbackRef: focusFallback })
  const resumeMotion = useDialogFocusReturn({ open: confirmResume, surfaceRef: resumeSurface, fallbackRef: focusFallback })
  const removeAnnouncement = useFocusAwareAnnounce(removeOutcome)
  const resumeAnnouncement = useFocusAwareAnnounce(resumeOutcome)
  const remove = useMutation({ mutationFn: (policy: ApprovalPolicy) => api.deleteApprovalPolicy(policy.id, policy.revision), onSuccess: () => { setDeleting(null); workbench.select(null); void client.invalidateQueries({ queryKey: ['approval-policies'] }); announce('Approval policy deleted. Existing grants are unchanged.', { polite: true }) } })
  const pause = useMutation({ mutationFn: (paused: boolean) => api.setApprovalEvaluator(paused), onSuccess: value => { client.setQueryData(['approval-evaluator'], value); setConfirmResume(false) } })
  const selected = policies.data?.find(p => p.id === workbench.selectedId)
  const catalog = useEnvironmentCatalog()
  const centers = useQuery({ queryKey: ['cost-centers'], queryFn: () => api.listCostCenters() })
  const formRevision = selected?.answerRule?.formRevision ?? 0
  const form = useQuery({ queryKey: ['request-form-revision', formRevision], queryFn: () => api.getRequestFormRevision(formRevision), enabled: formRevision > 0, staleTime: Infinity, retry: false })
  const names = { catalog: catalog.data, centers: centers.data, resources: resources.map(item => ({ id: item.resource.id, label: item.label })) }
  useLayoutEffect(() => { if (deleting && remove.isError) removeOutcome.current?.focus() }, [deleting, remove.isError, remove.submittedAt])
  useLayoutEffect(() => { if (confirmResume && pause.isError) resumeOutcome.current?.focus() }, [confirmResume, pause.isError, pause.submittedAt])
  if (workbench.mode === 'new' || (workbench.mode === 'edit' && selected)) return <ApprovalPolicyEditor key={selected?.id ?? 'new'} resources={resources} value={workbench.mode === 'edit' ? selected : undefined} onBack={() => workbench.close()} onSaved={id => { void client.invalidateQueries({ queryKey: ['approval-policies'] }); completeWorkspaceNavigation(() => workbench.close(id)) }} />
  return <div className={styles.stack}>
    <section className={styles.section}>
      <div className={styles.toolbar}><Title3 as="h2">Automatic approval evaluator</Title3>
        {evaluator.data && <Badge>{evaluator.data.paused ? 'Paused' : 'Running'}</Badge>}
        <Button {...restoreFocus} disabled={!evaluator.data} disabledFocusable={pause.isPending} onClick={() => {
          if (pause.isPending) return
          if (evaluator.data?.paused) { pause.reset(); setConfirmResume(true) } else pause.mutate(true)
        }}>{evaluator.data?.paused ? 'Resume evaluator' : 'Pause evaluator'}</Button>
      </div>
      <Text>While this is paused, no policy approves anything, even one that is on.</Text>
      {evaluator.isPending && <Loading label="Loading evaluator state" />}
      {evaluator.isError && <><ErrorState error={evaluator.error} /><Button onClick={() => void evaluator.refetch()}>Retry evaluator</Button></>}
      {evaluator.data && <Text>Last run: {evaluator.data.lastSucceededAt ? new Date(evaluator.data.lastSucceededAt).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : 'not yet'} · Requests waiting: {evaluator.data.pendingCount}. {evaluator.data.lastError}</Text>}
      {pause.isError && <AnnounceProvider value={resumeAnnouncement}><ErrorState context="action" title="Unable to update the evaluator" error={pause.error} announcementKey={pause.submittedAt} /></AnnounceProvider>}
    </section>
    {policies.isError && <><ErrorState error={policies.error} /><Button onClick={() => void policies.refetch()}>Retry policies</Button></>}
    <ResourceWorkbench focusReturnRef={focusFallback} title="Approval policies" description="A policy approves simple requests for you. New policies are off until you turn them on."
      items={policies.data ?? []} getId={p => p.id} selectedId={workbench.selectedId} onSelect={workbench.select}
      listLabel="Approval policies" detailLabel="Selected approval policy"
      actions={<Button appearance="primary" onClick={() => workbench.open('new', null)}>New approval policy</Button>}
      emptyList={policies.isPending ? <Loading label="Loading approval policies" /> : 'No approval policies yet. A person decides every request.'}
      renderListItem={p => <div className={styles.stack}><strong>{p.name}</strong><Text>{p.scope.environments.map(key => environmentLabel(catalog.data, key)).join(', ')}</Text><Badge appearance="outline">{p.enabled ? 'On' : 'Off'}</Badge></div>}
      renderDetail={p => <div className={styles.stack}>
        <Title3 as="h3">{p.name}</Title3>{p.description && <Text>{p.description}</Text>}
        <dl className={styles.facts}>
          <div><dt>Status</dt><dd>{p.enabled ? 'On' : 'Off'}</dd></div>
          <div><dt>Which requests</dt><dd>{describeScope(p, names)}</dd></div>
          <div><dt>Which answers are OK</dt><dd>{form.isError ? "The form version this policy reads couldn't be loaded." : describeAnswers(p.answerRule, form.data?.definition.questions).map((line, index) => <div key={index}>{line}</div>)}</dd></div>
          <div><dt>What they get</dt><dd>{describeGrant(p.grantTemplate.enforcement, p.grantTemplate.costCenterId, centers.data).map((line, index) => <div key={index}>{line}</div>)}</dd></div>
          <div><dt>When it runs</dt><dd>{describeTiming(p).map((line, index) => <div key={index}>{line}</div>)}</dd></div>
        </dl>
        <div className={styles.toolbar}><Button appearance="primary" onClick={() => workbench.open('edit', p.id)}>Edit policy</Button><Button {...restoreFocus} onClick={() => { remove.reset(); setDeleting(p) }}>Delete policy</Button></div>
      </div>} />
    <Dialog open={Boolean(deleting)} surfaceMotion={removeMotion} onOpenChange={(_, d) => { if (!d.open && !remove.isPending) setDeleting(null) }}><DialogSurface ref={removeSurface}><DialogBody><DialogTitle>Delete approval policy?</DialogTitle><DialogContent>
      Future evaluations will no longer use {deleting?.name}. Existing grants are unchanged.
      {remove.isError && <AnnounceProvider value={removeAnnouncement}><div ref={removeOutcome} tabIndex={-1}><ErrorState context="action" title="Unable to delete the policy" error={remove.error} announcementKey={remove.submittedAt} /></div></AnnounceProvider>}
    </DialogContent><DialogActions><Button disabledFocusable={remove.isPending} onClick={() => setDeleting(null)}>Cancel</Button><Button disabledFocusable={remove.isPending} appearance="primary" onClick={() => { if (deleting && !remove.isPending) remove.mutate(deleting) }}>Delete policy</Button></DialogActions></DialogBody></DialogSurface></Dialog>
    <Dialog open={confirmResume} surfaceMotion={resumeMotion} onOpenChange={(_, d) => setConfirmResume(d.open)}><DialogSurface ref={resumeSurface}><DialogBody><DialogTitle>Resume automatic approvals?</DialogTitle><DialogContent>Enabled policies may approve pending requests during their configured windows. Grants still need plan review/apply. {pause.isError && <AnnounceProvider value={resumeAnnouncement}><div ref={resumeOutcome} tabIndex={-1}><ErrorState context="action" title="Unable to resume the evaluator" error={pause.error} announcementKey={pause.submittedAt} /></div></AnnounceProvider>}</DialogContent><DialogActions><Button onClick={() => setConfirmResume(false)}>Cancel</Button><Button appearance="primary" disabledFocusable={pause.isPending} onClick={() => { if (!pause.isPending) pause.mutate(false) }}>Resume evaluator</Button></DialogActions></DialogBody></DialogSurface></Dialog>
  </div>
}
