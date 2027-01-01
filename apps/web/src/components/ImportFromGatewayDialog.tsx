import {
  Badge,
  AnnounceProvider,
  Button,
  Checkbox,
  Dialog,
  DialogBody,
  DialogSurface,
  DialogTitle,
  Field,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Text,
} from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import { environmentFindingsQueryKey } from '../environments'
import { AI_KIND_LABELS } from '../labels'
import type { Gateway } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { useFocusAwareAnnounce } from './useFocusAwareAnnounce'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import {
  WorkspaceDialog,
  WorkspaceDialogActions,
  WorkspaceDialogContent,
} from './WorkspaceDialog'
import { completeWorkspaceNavigation } from './WorkspaceLeaveGuard'
import styles from './ImportFromGatewayDialog.module.css'

export type ImportKind = 'apis' | 'mcpServers' | 'governedApis'

/** The subset of a candidate this dialog renders, shared by every resource kind. */
interface Candidate {
  apiName: string
  displayName: string
  path: string
  recommended: boolean
  alreadyImported: boolean
  /** Right-hand detail column: an AI kind for model APIs, a transport for MCP servers. */
  detail: string
  /** Why this one can't be picked, when it is managed as another kind. */
  elsewhere?: string
  signals: string[]
}

const COPY: Record<
  ImportKind,
  { title: string; noun: string; singular: string; plural: string; empty: string; unsynced: string }
> = {
  apis: {
    title: 'Import model APIs from a gateway',
    noun: 'Model API',
    singular: 'model API',
    plural: 'model APIs',
    empty: 'MOSAIC did not observe any APIs on this gateway.',
    unsynced:
      'This gateway has not been synchronised yet. Sync it so MOSAIC imports what the gateway ' +
      'actually contains.',
  },
  governedApis: {
    title: 'Import APIs from a gateway',
    noun: 'API',
    singular: 'API',
    plural: 'APIs',
    empty: 'MOSAIC did not observe any APIs on this gateway.',
    unsynced:
      'This gateway has not been synchronised yet. Sync it so MOSAIC imports what the gateway ' +
      'actually contains.',
  },
  mcpServers: {
    title: 'Import MCP servers from a gateway',
    noun: 'MCP server',
    singular: 'MCP server',
    plural: 'MCP servers',
    empty: 'MOSAIC did not observe any MCP servers on this gateway.',
    unsynced:
      'This gateway has not been synchronised yet. Sync it so MOSAIC imports what the gateway ' +
      'actually contains.',
  },
}

const IMPORTED_QUERY: Record<ImportKind, string> = {
  apis: 'model-apis',
  governedApis: 'governed-apis',
  mcpServers: 'mcp-servers',
}

interface ImportFromGatewayProps {
  kind: ImportKind
  mutationKey?: readonly unknown[]
  open: boolean
  initialGatewayId?: string | null
  onClose: (importedId?: string) => void
  onImported: (count: number) => void
  surface?: 'workspace' | 'dialog'
}

export function ImportFromGatewayDialog(props: ImportFromGatewayProps) {
  const [session, setSession] = useState({ open: props.open, key: 0 })
  if (props.open && !session.open) setSession({ open: true, key: session.key + 1 })
  else if (!props.open && session.open) setSession({ ...session, open: false })
  return <ImportFromGatewaySession key={session.key} {...props} />
}

function ImportFromGatewaySession({
  kind,
  mutationKey,
  open,
  initialGatewayId,
  onClose,
  onImported,
  surface = 'workspace',
}: ImportFromGatewayProps) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const copy = COPY[kind]
  const [gatewayId, setGatewayId] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [touched, setTouched] = useState(false)
  const [gatewayTouched, setGatewayTouched] = useState(false)
  const appliedInitialGatewayRef = useRef(false)
  const surfaceRef = useRef<HTMLDivElement>(null)
  const surfaceMotion = useDialogFocusReturn({ open: open && surface === 'dialog', surfaceRef })

  const gateways = useQuery({
    queryKey: ['gateways'],
    queryFn: () => api.listGateways(),
    enabled: open,
  })

  const gatewayOptions: Gateway[] = useMemo(() => gateways.data ?? [], [gateways.data])

  useEffect(() => {
    if (!open) {
      appliedInitialGatewayRef.current = false
      setGatewayTouched(false)
      return
    }
    // The requested gateway is applied once per opening. Re-applying it on every gateway refetch
    // would drag the administrator back after they picked a different one from the list.
    const requested =
      !appliedInitialGatewayRef.current &&
      initialGatewayId &&
      gatewayOptions.some((item) => item.id === initialGatewayId)
        ? initialGatewayId
        : null
    if (requested) {
      appliedInitialGatewayRef.current = true
    }
    // Prefer a gateway that has actually been synced; an unsynced one can import nothing.
    const fallback =
      gatewayOptions.find((item) => item.lastSyncedAt)?.id ?? gatewayOptions[0]?.id ?? ''
    setGatewayId((current) => requested ?? (current || fallback))
  }, [open, initialGatewayId, gatewayOptions])

  const candidatesQuery = useQuery({
    queryKey: ['import-candidates', kind, gatewayId],
    queryFn: async (): Promise<{ candidates: Candidate[]; unsupported: boolean }> => {
      if (kind === 'apis') {
        const result = await api.listImportableApis(gatewayId)
        return {
          unsupported: false,
          candidates: result.candidates.map((item) => ({
            apiName: item.apiName,
            displayName: item.displayName,
            path: item.path,
            recommended: item.recommended,
            alreadyImported: item.alreadyImported,
            detail: AI_KIND_LABELS[item.aiKind] || 'Not recognised',
            signals: item.aiSignals,
          })),
        }
      }
      if (kind === 'governedApis') {
        const result = await api.listGovernedApiCandidates(gatewayId)
        return {
          unsupported: false,
          candidates: result.candidates.map((item) => ({
            apiName: item.apiName,
            displayName: item.displayName,
            path: item.path,
            recommended: false,
            alreadyImported: item.governedAs === 'api',
            elsewhere:
              item.governedAs === 'modelApi'
                ? 'Managed under Models'
                : item.governedAs === 'mcpServer'
                  ? 'Managed under MCPs'
                  : undefined,
            // A product can also let callers in without a key, and this list doesn't have the products.
            detail: `${item.operationCount} operation${item.operationCount === 1 ? '' : 's'}${item.subscriptionRequired ? '' : ' · No key required'}`,
            signals: [
              ...(!item.governedAs && item.aiKind !== 'none'
                ? [`Looks like a model API (${AI_KIND_LABELS[item.aiKind]}). It usually belongs in Models.`]
                : []),
              ...(item.inLatestSync === true
                ? []
                : ['The last sync couldn\'t confirm that this API is still on the gateway.']),
            ],
          })),
        }
      }
      const result = await api.listImportableMcpServers(gatewayId)
      return {
        unsupported: result.support === 'unavailable',
        candidates: result.candidates.map((item) => ({
          apiName: item.apiName,
          displayName: item.displayName,
          path: item.path,
          recommended: item.recommended,
          alreadyImported: item.alreadyImported,
          detail:
            item.kind === 'passthrough'
              ? `Passthrough · ${item.transportType}`
              : `${item.toolCount} tool${item.toolCount === 1 ? '' : 's'}`,
          signals: [],
        })),
      }
    },
    enabled: open && gatewayId !== '',
  })

  const candidates = useMemo(
    () => candidatesQuery.data?.candidates ?? [],
    [candidatesQuery.data],
  )
  const findingsQuery = useQuery({
    queryKey: environmentFindingsQueryKey(gatewayId),
    queryFn: () => api.listEnvironmentFindings(gatewayId),
    enabled: open && gatewayId !== '',
  })
  const findingsByApiName = useMemo(() => {
    const map = new Map<string, string[]>()
    for (const finding of findingsQuery.data?.items ?? []) {
      if ((finding.subject.kind === 'api' || finding.subject.kind === 'mcpServer') && finding.subject.apiName) {
        map.set(finding.subject.apiName, [...(map.get(finding.subject.apiName) ?? []), finding.message])
      }
    }
    return map
  }, [findingsQuery.data])

  useEffect(() => {
    // Detection pre-checks; it does not decide. Reset only when a fresh list arrives, so an
    // administrator's manual changes are never quietly undone.
    setSelected(
      new Set(
        candidates
          .filter((item) => item.recommended && !item.alreadyImported)
          .map((item) => item.apiName),
      ),
    )
    setTouched(false)
  }, [candidates])

  const importMutation = useMutation({
    mutationKey,
    mutationFn: async (apiNames: string[]) =>
      kind === 'apis'
        ? await api.importModelApis(gatewayId, apiNames)
        : kind === 'governedApis'
          ? await api.importGovernedApis(gatewayId, apiNames)
          : await api.importMcpServers(gatewayId, apiNames),
    onSuccess: async (imported) => {
      await queryClient.invalidateQueries({
        queryKey: [IMPORTED_QUERY[kind]],
      })
      await queryClient.invalidateQueries({ queryKey: ['import-candidates'] })
      onImported(imported.length)
      completeWorkspaceNavigation(() => onClose(imported[0]?.id))
    },
  })

  // An explicit import failure takes focus; the next opening gets a fresh attempt.
  const failureRef = useRef<HTMLDivElement>(null)
  const announcement = useFocusAwareAnnounce(failureRef)
  const failure = importMutation.error
  const shownFailure = useRef(failure)
  useLayoutEffect(() => {
    const shown = shownFailure.current
    shownFailure.current = failure
    if (!open || !failure || Object.is(failure, shown)) return
    failureRef.current?.focus()
  }, [open, failure])

  function toggle(apiName: string, checked: boolean) {
    setTouched(true)
    setSelected((current) => {
      const next = new Set(current)
      if (checked) {
        next.add(apiName)
      } else {
        next.delete(apiName)
      }
      return next
    })
  }

  const selectable = candidates.filter((item) => !item.alreadyImported && !item.elsewhere)
  const selectedCount = selected.size
  const selectedGateway = gatewayOptions.find((item) => item.id === gatewayId)
  const neverSynced = selectedGateway !== undefined && !selectedGateway.lastSyncedAt
  const unsupported = candidatesQuery.data?.unsupported === true

  const actions = (requestClose: () => void) => <WorkspaceDialogActions>
    <Text size={200} className={styles.footerNote}>
      {selectedCount} selected{!touched && selectedCount > 0 ? ' by detection' : ''}
    </Text>
    {surface === 'dialog' && <Button appearance="secondary" disabledFocusable={importMutation.isPending} onClick={requestClose}>Cancel</Button>}
    <Button appearance="primary" disabled={selectedCount === 0} disabledFocusable={importMutation.isPending}
      onClick={() => { if (!importMutation.isPending && selectedCount > 0) importMutation.mutate([...selected]) }}>
      {importMutation.isPending ? 'Importing...' : `Import ${selectedCount}`}
    </Button>
  </WorkspaceDialogActions>
  const content = (requestClose: () => void) => (
        <>
          <WorkspaceDialogContent>
            <div className={styles.intro}>
              <Text>
                Importing records that MOSAIC governs{' '}
                {selectedCount === 1 ? `this ${copy.singular}` : `these ${copy.plural}`}. It creates nothing in Azure and changes no API Management
                configuration.
              </Text>
            </div>

            <div className={styles.controls}>
              <Field label="Gateway" className={styles.gatewayField}>
                <Select
                  aria-label="Gateway to import from"
                  value={gatewayId}
                  disabled={importMutation.isPending}
                  onChange={(event) => { setGatewayTouched(true); setGatewayId(event.target.value) }}
                >
                  {gatewayOptions.length === 0 && <option value="">No gateways registered</option>}
                  {gatewayOptions.map((gateway) => (
                    <option key={gateway.id} value={gateway.id}>
                      {gateway.name}
                      {gateway.environmentLabel ? ` · ${gateway.environmentLabel}` : ''}
                    </option>
                  ))}
                </Select>
              </Field>
              <div className={styles.selectionActions}>
                <Button
                  appearance="secondary"
                  disabled={selectable.length === 0}
                  onClick={() => {
                    setTouched(true)
                    setSelected(new Set(selectable.map((item) => item.apiName)))
                  }}
                >
                  Select all
                </Button>
                {/* Pressing Clear leaves nothing to clear. A browser takes focus off a button that becomes
                    disabled, so Clear stays focusable. */}
                <Button
                  appearance="secondary"
                  disabledFocusable={selectedCount === 0}
                  onClick={() => {
                    setTouched(true)
                    setSelected(new Set())
                  }}
                >
                  Clear
                </Button>
              </div>
            </div>

            {gateways.isError && <ErrorState error={gateways.error} />}

            {neverSynced && (
              <MessageBar intent="warning">
                <MessageBarBody>
                  <MessageBarTitle>Not synchronised</MessageBarTitle>
                  {copy.unsynced}
                </MessageBarBody>
              </MessageBar>
            )}

            {unsupported && (
              <MessageBar intent="info">
                <MessageBarBody>
                  <MessageBarTitle>MCP servers are not available here</MessageBarTitle>
                  This API Management service does not support MCP servers on the management API
                  version they require.
                </MessageBarBody>
              </MessageBar>
            )}

            {importMutation.isError && (
              <AnnounceProvider value={announcement}><div ref={failureRef} tabIndex={-1}>
                <ErrorState context="action" title={`Unable to import ${copy.plural}`} error={importMutation.error} announcementKey={importMutation.submittedAt} />
              </div></AnnounceProvider>
            )}

            {candidatesQuery.isPending && gatewayId !== '' && (
              <Loading label={`Loading ${copy.plural}...`} />
            )}
            {candidatesQuery.isError && <ErrorState error={candidatesQuery.error} />}

            {candidatesQuery.isSuccess &&
              (candidates.length === 0 ? (
                <Text>{copy.empty}</Text>
              ) : (
                <div className={styles.tableScroll}>
                  <Table size="small" aria-label={`${copy.plural} available to import`}>
                    <TableHeader>
                      <TableRow>
                        <TableHeaderCell>Import</TableHeaderCell>
                        <TableHeaderCell>{copy.noun}</TableHeaderCell>
                        <TableHeaderCell>Detail</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {candidates.map((candidate) => (
                        <TableRow key={candidate.apiName}>
                          <TableCell>
                            <Checkbox
                              aria-label={`Import ${candidate.displayName}`}
                              checked={
                                candidate.alreadyImported || selected.has(candidate.apiName)
                              }
                              disabled={candidate.alreadyImported || Boolean(candidate.elsewhere)}
                              onChange={(_, data) =>
                                toggle(candidate.apiName, data.checked === true)
                              }
                            />
                          </TableCell>
                          <TableCell>
                            <div className={styles.nameCell}>
                              <Text weight="semibold">{candidate.displayName}</Text>
                              <Text size={200} className={styles.pathText}>
                                /{candidate.path}
                              </Text>
                              {candidate.signals.length > 0 && (
                                <div className={styles.signals}>
                                  {candidate.signals.map((signal) => (
                                    <Text key={signal} size={200}>
                                      {signal}
                                    </Text>
                                  ))}
                                </div>
                              )}
                              {(findingsByApiName.get(candidate.apiName) ?? []).map((message) => (
                                <MessageBar key={message} intent="warning">
                                  <MessageBarBody>{message}</MessageBarBody>
                                </MessageBar>
                              ))}
                            </div>
                          </TableCell>
                          <TableCell>
                            <div className={styles.nameCell}>
                              <Text size={200}>{candidate.detail}</Text>
                              {candidate.elsewhere ? (
                                <Badge appearance="outline">{candidate.elsewhere}</Badge>
                              ) : candidate.alreadyImported ? (
                                <Badge appearance="tint" className={styles.importedBadge}>
                                  Already imported
                                </Badge>
                              ) : (
                                candidate.recommended && (
                                  <Badge appearance="tint" className={styles.recommendedBadge}>
                                    Recommended
                                  </Badge>
                                )
                              )}
                            </div>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              ))}
          </WorkspaceDialogContent>
          {surface === 'dialog' && actions(requestClose)}
        </>
  )
  if (surface === 'dialog') {
    return <Dialog open={open} surfaceMotion={surfaceMotion} onOpenChange={(_, data) => !data.open && !importMutation.isPending && onClose()}>
      <DialogSurface ref={surfaceRef}><DialogBody><DialogTitle>{copy.title}</DialogTitle>{content(() => onClose())}</DialogBody></DialogSurface>
    </Dialog>
  }
  return <WorkspaceDialog open={open} title={copy.title} dirty={touched || gatewayTouched} actions={actions}
    pending={importMutation.isPending} onOpenChange={(_, data) => !data.open && onClose()}>
    {content}
  </WorkspaceDialog>
}
