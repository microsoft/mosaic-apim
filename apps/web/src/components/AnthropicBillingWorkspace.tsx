import {
  Badge, Button, Checkbox, Field, Input, MessageBar, MessageBarBody, Radio, Text,
} from '@fluentui/react-components'
import { ArrowUploadRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useId, useState } from 'react'
import { ApiError, useMosaicApi } from '../api'
import {
  billingDraft, billingDraftProblems, draftSchedule, draftSignIn, sameSignIn,
  type AnthropicBillingDraft,
} from '../anthropic-billing'
import type { AnthropicBillingConnectionView } from '../types'
import { CopyButton } from './CopyButton'
import { WorkspaceEditorFrame } from './WorkspaceEditorFrame'
import { completeWorkspaceNavigation } from './WorkspaceLeaveGuard'
import styles from './AnthropicBillingWorkspace.module.css'

// Anthropic's own guide gives only the commercial address.
const GOVERNMENT_ISSUER = 'https://login.microsoftonline.us/<tenant ID>/v2.0'
const CLOUD_UNKNOWN = 'MOSAIC can’t tell whether its API runs in Azure Government. If it does, the sign-in and '
  + 'the two reports go to a commercial service outside it.'

type Way = 'upload' | 'connect'
type FormProps = {
  draft: AnthropicBillingDraft
  problems: ReturnType<typeof billingDraftProblems>
  onChange: (change: Partial<AnthropicBillingDraft>) => void
}

function WhatEachWayMeans() {
  return (
    <div className="table-scroll">
      <table className={styles.compare} aria-label="The two ways compared">
        <thead>
          <tr><th><span className="sr-only">Question</span></th><th>You upload a file</th><th>MOSAIC fetches them</th></tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">What MOSAIC can do at Anthropic</th>
            <td>Nothing</td>
            <td>
              Get a short-lived token that can manage the whole organization: its members, workspaces and
              API keys. Anthropic has no token that can only read these reports
            </td>
          </tr>
          <tr>
            <th scope="row">What MOSAIC does there</th>
            <td>Nothing</td>
            <td>Reads the usage report and the cost report of one workspace</td>
          </tr>
          <tr>
            <th scope="row">What you do each month</th>
            <td>Run the script and upload the file</td>
            <td>Nothing, or one click</td>
          </tr>
          <tr>
            <th scope="row">If MOSAIC’s API were taken over</th>
            <td>Nothing at Anthropic is exposed</td>
            <td>The attacker could manage the organization until you archive the rule</td>
          </tr>
          <tr>
            <th scope="row">How to stop it</th>
            <td>Nothing to stop</td>
            <td>Archive the rule in the Claude Console</td>
          </tr>
        </tbody>
      </table>
    </div>
  )
}

function WayCard({ chosen, title, badge, children, onChoose }: {
  chosen: boolean
  title: string
  badge: ReactNode
  children: ReactNode
  onChoose: () => void
}) {
  const about = useId()
  return (
    // The radio button is what a keyboard and a screen reader use. The card only makes it easier to hit.
    <div className={chosen ? styles.wayChosen : styles.way} onClick={onChoose}>
      <div className={styles.wayHead}>
        <Radio name="anthropic-billing-way" checked={chosen} onChange={onChoose} aria-describedby={about}
          label={<strong>{title}</strong>} />
        {badge}
      </div>
      <Text id={about}>{children}</Text>
    </div>
  )
}

function Ways({ way, onChange }: { way: Way | null; onChange: (way: Way) => void }) {
  return (
    <div className={styles.ways} role="radiogroup" aria-label="How MOSAIC gets the figures">
      <WayCard chosen={way === 'upload'} title="You export a file and upload it" onChoose={() => onChange('upload')}
        badge={<Badge appearance="tint" color="success">MOSAIC holds nothing</Badge>}>
        An administrator of your Anthropic organization runs a script on their own computer once a month, and
        uploads the file it writes.
      </WayCard>
      <WayCard chosen={way === 'connect'} title="MOSAIC fetches them" onChoose={() => onChange('connect')}
        badge={<Badge appearance="tint" color="warning">Administrator access</Badge>}>
        MOSAIC’s API signs in to Anthropic by itself, when you ask or once a month. Nobody has to run anything.
      </WayCard>
    </div>
  )
}

/** The object ID that the rule at Anthropic has to name. */
function ApiIdentity() {
  const api = useMosaicApi()
  const status = useQuery({
    queryKey: ['directory', 'status', 'permissions'],
    queryFn: () => api.getDirectoryStatus(true),
  })
  const objectId = status.data?.apiIdentity?.objectId
  if (status.isPending) return <Text size={200} className={styles.muted}>Reading the object ID of MOSAIC’s API…</Text>
  if (!objectId) {
    return (
      <Text>
        MOSAIC couldn’t read the object ID of its API’s identity. In the Azure portal, open the App Service that
        runs MOSAIC’s API, then <strong>Identity</strong> &gt; <strong>System assigned</strong>, and copy the
        object (principal) ID.
      </Text>
    )
  }
  return (
    <div className={styles.identity}>
      <div>
        <Text block size={200} className={styles.muted}>Object ID of MOSAIC’s API identity</Text>
        <code>{objectId}</code>
      </div>
      <CopyButton value={objectId} label="object ID" />
    </div>
  )
}

function Setup({ government }: { government: boolean }) {
  return (
    <details className={styles.details}>
      <summary>How to set this up in the Claude Console</summary>
      <ol className={styles.setup}>
        <li>
          In Microsoft Entra, make an app registration that stands for Anthropic, set to version 2 tokens, and
          copy its application ID URI. If a gateway of yours already signs in to Anthropic without a key, use that one.
        </li>
        <li>
          In the Claude Console, open <strong>Workload identity</strong>, choose <strong>Connect workload</strong> &gt;{' '}
          <strong>Microsoft Entra</strong>, and pick version 2 as the token issuer. Then edit the issuer so that it
          accepts tokens that last 24 hours. If a gateway of yours already signs in this way, this is done.
          {government && <> If MOSAIC’s API runs in Azure Government, register the issuer as <code>{GOVERNMENT_ISSUER}</code>.</>}
        </li>
        <li>Make a service account with the <strong>admin</strong> role, and add it to the workspace.</li>
        <li>
          Make one rule for that service account, for billing only:
          <ul>
            <li><strong>Object ID:</strong> the one below, exactly. Without it, every identity in your tenant could use the rule.</li>
            <li><strong>Audience:</strong> the client ID of the app registration from step 1.</li>
            <li><strong>Scope:</strong> <code>org:admin</code>. Anthropic offers no smaller one for these reports.</li>
            <li><strong>Token lifetime:</strong> 10 minutes.</li>
          </ul>
        </li>
        <li>Copy the rule’s ID and your organization’s ID into this form.</li>
      </ol>
      <ApiIdentity />
    </details>
  )
}

function ConnectionFields({ draft, problems, onChange, saved, government }: FormProps & {
  saved: boolean
  government: boolean
}) {
  return (
    <div className={styles.section}>
      <h3>Connection</h3>
      <div className={styles.fields}>
        <Field label="Connection name" required validationMessage={problems.name}>
          <Input value={draft.name} maxLength={120} onChange={(_, data) => onChange({ name: data.value })} />
        </Field>
      </div>
      {saved && (
        <>
          <dl className={styles.facts}>
            <div><dt>Anthropic organization ID</dt><dd><code>{draft.organizationId}</code></dd></div>
            <div><dt>Workspace ID</dt><dd><code>{draft.workspaceId}</code></dd></div>
          </dl>
          <Text size={200} className={styles.muted}>
            These two can’t change, because the months it fetched are that workspace’s. For another one, add a new
            connection.
          </Text>
        </>
      )}
      <div className={styles.fields}>
        {!saved && (
          <>
            <Field label="Anthropic organization ID" required hint="On the Organization page of the Claude Console."
              validationMessage={problems.organizationId}>
              <Input value={draft.organizationId} spellCheck={false} placeholder="00000000-0000-0000-0000-000000000000"
                onChange={(_, data) => onChange({ organizationId: data.value })} />
            </Field>
            <Field label="Workspace ID" required validationMessage={problems.workspaceId}
              hint="The workspace whose usage and cost MOSAIC reads. It starts with wrkspc_.">
              <Input value={draft.workspaceId} spellCheck={false} placeholder="wrkspc_…"
                onChange={(_, data) => onChange({ workspaceId: data.value })} />
            </Field>
          </>
        )}
        <Field label="Billing rule ID" required validationMessage={problems.ruleId}
          hint="The federation rule you made for billing, not a gateway’s sign-in rule. It starts with fdrl_.">
          <Input value={draft.ruleId} spellCheck={false} placeholder="fdrl_…"
            onChange={(_, data) => onChange({ ruleId: data.value })} />
        </Field>
        <Field label="Microsoft Entra application ID URI" required validationMessage={problems.entraAudience}
          hint="What MOSAIC’s API asks Microsoft Entra for a token for. The rule must name the same application.">
          <Input value={draft.entraAudience} spellCheck={false} placeholder="api://00000000-0000-0000-0000-000000000000"
            onChange={(_, data) => onChange({ entraAudience: data.value })} />
        </Field>
      </div>
      <Setup government={government} />
    </div>
  )
}

function ScheduleFields({ draft, problems, onChange }: FormProps) {
  return (
    <div className={styles.section}>
      <h3>Fetch every month, or only when you ask</h3>
      <Text size={200} className={styles.muted}>
        Either way MOSAIC only prepares a draft for an administrator to review. It never publishes a rate.
      </Text>
      <Checkbox label="Fetch last month’s figures every month" checked={draft.scheduled}
        onChange={(_, data) => onChange({ scheduled: Boolean(data.checked) })} />
      {draft.scheduled && (
        <div className={styles.fields}>
          <Field label="Day of month (1–28)" validationMessage={problems.dayOfMonth}
            hint="Anthropic can still change a month’s figures for about a week after it ends, so MOSAIC suggests day 8.">
            <Input type="number" min={1} max={28} value={draft.dayOfMonth}
              onChange={(_, data) => onChange({ dayOfMonth: data.value })} />
          </Field>
          <Field label="Time" hint="In the time zone beside it." validationMessage={problems.time}>
            <Input value={draft.time} placeholder="04:00" onChange={(_, data) => onChange({ time: data.value })} />
          </Field>
          <Field label="Time zone" validationMessage={problems.timeZone}>
            <Input value={draft.timeZone} placeholder="UTC" onChange={(_, data) => onChange({ timeZone: data.value })} />
          </Field>
        </div>
      )}
    </div>
  )
}

/**
 * The two ways to bring in a month of Anthropic's figures, side by side, and the settings of the one
 * that lets MOSAIC fetch them. A saved connection opens with that choice already made.
 */
export function AnthropicBillingWorkspace({ connection, initialName, notice, onClose, onUpload }: {
  connection: AnthropicBillingConnectionView | null
  /** What was already typed as the name before Anthropic was chosen. */
  initialName?: string
  /** What the API says in Azure Government, which this leaves. Null in another cloud, undefined if it isn't known. */
  notice: string | null | undefined
  onClose: () => void
  onUpload: () => void
}) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const [opened, setOpened] = useState(connection)
  const [way, setWay] = useState<Way | null>(connection ? 'connect' : null)
  const [draft, setDraft] = useState(() => billingDraft(connection, initialName))
  const [dirty, setDirty] = useState(false)
  // How often saving was tried with something missing or wrong. Each try points it out again.
  const [refused, setRefused] = useState(0)
  const problems = billingDraftProblems(draft)
  const incomplete = Object.keys(problems).length > 0

  const save = useMutation({
    mutationFn: () => {
      const settings = { name: draft.name.trim(), schedule: draftSchedule(draft) }
      const signIn = draftSignIn(draft)
      if (!opened) return api.createAnthropicBillingConnection({ ...settings, signIn })
      return api.updateAnthropicBillingConnection(opened.id, {
        ...settings,
        // Left out when it's the same, so that a rename doesn't depend on the rule.
        ...(sameSignIn(signIn, opened.signIn) ? {} : { signIn }),
        version: opened.version,
      })
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['pricing', 'billing', 'anthropic-connections'] })
      await queryClient.invalidateQueries({ queryKey: ['pricing', 'overview'] })
      completeWorkspaceNavigation(onClose)
    },
  })
  // A rule that a gateway uses is a conflict too, and loading the connection again wouldn't help.
  const stale = opened !== null && save.error instanceof ApiError && save.error.status === 409
    && save.error.body?.details?.reason !== 'ruleInUse'

  const reload = useMutation({
    mutationFn: (id: string) => api.getAnthropicBillingConnection(id),
    onSuccess: (latest) => {
      setOpened(latest)
      setDraft(billingDraft(latest))
      setDirty(false)
      save.reset()
    },
  })
  const failure = reload.error ?? save.error

  function change(part: Partial<AnthropicBillingDraft>) {
    setDirty(true)
    setDraft((current) => ({ ...current, ...part }))
  }

  function submit() {
    if (save.isPending) return
    if (incomplete) setRefused((times) => times + 1)
    else {
      reload.reset()
      save.mutate()
    }
  }

  const form = { draft, problems: refused ? problems : {}, onChange: change }
  return (
    <WorkspaceEditorFrame
      title={opened ? `Edit ${opened.name}` : 'Anthropic billing figures'}
      description={opened
        ? 'MOSAIC’s API signs in to Anthropic with these settings, and reads the usage and cost of one workspace.'
        : 'There are two ways to bring a month of Anthropic’s usage and cost into MOSAIC. They give the same figures.'}
      backLabel="Back to Billing data" onBack={onClose} onCancel={onClose}
      dirty={dirty} pending={save.isPending}
      error={failure
        ? failure instanceof Error ? failure.message : 'Unable to save the connection.'
        : undefined}
      validationSummary={refused > 0 && incomplete ? 'Some fields are missing or wrong. Each one says what it needs.' : undefined}
      errorKey={`${refused}-${save.submittedAt}-${reload.submittedAt}`}
      actions={stale && opened
        ? <Button disabled={reload.isPending} onClick={() => reload.mutate(opened.id)}>Reload latest connection</Button>
        : undefined}
      primaryAction={way === 'connect'
        ? { label: opened ? 'Save connection' : 'Create connection', onClick: submit }
        : undefined}
    >
      {(requestLeave) => (
        <>
          {!opened && <Ways way={way} onChange={setWay} />}
          {notice !== null && (
            <MessageBar intent="warning" layout="multiline"><MessageBarBody>{notice ?? CLOUD_UNKNOWN}</MessageBarBody></MessageBar>
          )}
          {opened ? (
            <details className={styles.details}>
              <summary>What this connection can do at Anthropic</summary>
              <WhatEachWayMeans />
            </details>
          ) : (
            <div className={styles.section}>
              <h3>What each way means</h3>
              <WhatEachWayMeans />
            </div>
          )}
          {way === 'upload' && (
            <div className={styles.section}>
              <h3>Upload a file</h3>
              <Text>
                The steps and the script are under “Anthropic: export a month and upload it” in the pricing guide.
              </Text>
              <div>
                <Button appearance="primary" icon={<ArrowUploadRegular />} onClick={() => requestLeave(onUpload)}>Import billing file</Button>
              </div>
            </div>
          )}
          {way === 'connect' && (
            <form className={styles.form} noValidate onSubmit={(event) => { event.preventDefault(); submit() }}>
              <ConnectionFields {...form} saved={opened !== null} government={notice !== null} />
              <ScheduleFields {...form} />
            </form>
          )}
        </>
      )}
    </WorkspaceEditorFrame>
  )
}
