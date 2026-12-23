import {
  Badge,
  Button,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  Radio,
  RadioGroup,
  Select,
  Tag,
  TagGroup,
  Text,
  Title3,
} from '@fluentui/react-components'
import { AddRegular, ArrowDownRegular, ArrowUpRegular, DeleteRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useState } from 'react'
import { ApiError, useMosaicApi } from '../api'
import { BUDGET_LEVEL_LABELS, budgetBadgeColor } from '../budgets'
import {
  PERIOD_LABELS,
  type RoleDraft,
  draftsFrom,
  newRole,
  roleLimitText,
  roleUsedText,
  rolesFrom,
} from '../role-budgets'
import type { BudgetAction, BudgetPeriod, BudgetUnit, RoleBudgetsView, RoleMember } from '../types'
import { EmptyState, ErrorState, Loading } from './AsyncState'
import styles from './RoleBudgets.module.css'

const GUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

/** Finds the Entra groups and people a role covers. An object ID works without a search. */
function RoleMemberPicker({ role, onAdd }: { role: RoleDraft; onAdd: (member: RoleMember) => void }) {
  const api = useMosaicApi()
  const [kind, setKind] = useState<RoleMember['kind']>('group')
  const [query, setQuery] = useState('')
  const [searched, setSearched] = useState('')
  const typed = query.trim()

  useEffect(() => {
    const handle = window.setTimeout(() => setSearched(typed), 300)
    return () => window.clearTimeout(handle)
  }, [typed])

  const byId = GUID.test(typed)
  const search = useQuery({
    queryKey: ['directory', 'search', kind === 'group' ? 'group' : 'user', searched],
    queryFn: () => api.searchDirectory(kind === 'group' ? 'group' : 'user', searched, 8),
    enabled: searched.length >= 2 && !byId,
  })
  const label = role.name.trim() || 'this role'
  const taken = new Set(role.members.map((item) => `${item.kind}:${item.objectId.toLowerCase()}`))

  function add(objectId: string, name: string) {
    onAdd({ kind, objectId, name })
    setQuery('')
  }

  return (
    <div className={styles.picker}>
      <div className={styles.pickerRow}>
        <Select
          aria-label={`Who to add to ${label}`}
          value={kind}
          onChange={(_, data) => setKind(data.value as RoleMember['kind'])}
        >
          <option value="group">Entra group</option>
          <option value="person">Person</option>
        </Select>
        <Input
          aria-label={`Search for ${kind === 'group' ? 'a group' : 'a person'} to add to ${label}`}
          placeholder="Type a name or paste an object ID"
          value={query}
          onChange={(_, data) => setQuery(data.value)}
          // Enter would otherwise save the whole form.
          onKeyDown={(event) => event.key === 'Enter' && event.preventDefault()}
        />
      </div>
      {byId && (
        <Button size="small" onClick={() => add(typed, '')}>
          Add this object ID
        </Button>
      )}
      {!byId && typed.length >= 2 && typed === searched && (
        <>
          {search.isPending && <Loading label="Searching directory" />}
          {search.isError && (
            <Text size={200} className={styles.muted}>
              {search.error instanceof ApiError && search.error.body?.code === 'directory_disabled'
                ? 'Directory search needs Entra sign-in. Paste an object ID instead.'
                : 'The directory search failed. Try again, or paste an object ID.'}
            </Text>
          )}
          {search.data?.length === 0 && (
            <Text size={200} className={styles.muted}>
              No match in the directory.
            </Text>
          )}
          {search.data && search.data.length > 0 && (
            <ul className={styles.results} aria-label="Directory search results">
              {search.data.map((item) => {
                const name = item.displayName?.trim() || item.objectId
                return (
                  <li key={item.objectId}>
                    <Button
                      appearance="subtle"
                      size="small"
                      icon={<AddRegular />}
                      disabled={taken.has(`${kind}:${item.objectId.toLowerCase()}`)}
                      onClick={() => add(item.objectId, name)}
                    >
                      {item.detail ? `${name} (${item.detail})` : name}
                    </Button>
                  </li>
                )
              })}
            </ul>
          )}
        </>
      )}
    </div>
  )
}

interface RoleFieldsProps {
  role: RoleDraft
  index: number
  count: number
  onChange: (role: RoleDraft) => void
  onMove: (by: -1 | 1) => void
  onRemove: () => void
}

function RoleFields({ role, index, count, onChange, onMove, onRemove }: RoleFieldsProps) {
  const label = role.name.trim() || `Role ${index + 1}`
  const setLimit = (at: number, change: Partial<RoleDraft['limits'][number]>) =>
    onChange({ ...role, limits: role.limits.map((item, i) => (i === at ? { ...item, ...change } : item)) })
  return (
    <fieldset className={styles.role} aria-label={label}>
      <div className={styles.roleHeader}>
        <Field label="Role" className={styles.grow}>
          <Input
            aria-label={`Name of role ${index + 1}`}
            value={role.name}
            placeholder="Such as Engineer"
            onChange={(_, data) => onChange({ ...role, name: data.value })}
          />
        </Field>
        <div className={styles.roleActions}>
          {!role.default && (
            <>
              <Button appearance="subtle" icon={<ArrowUpRegular />} aria-label={`Move ${label} up`} disabled={index === 0} onClick={() => onMove(-1)} />
              <Button appearance="subtle" icon={<ArrowDownRegular />} aria-label={`Move ${label} down`} disabled={index >= count - 1} onClick={() => onMove(1)} />
            </>
          )}
          <Button appearance="subtle" icon={<DeleteRegular />} aria-label={`Remove ${label}`} onClick={onRemove} />
        </div>
      </div>
      {role.default ? (
        <Text size={200} className={styles.muted}>
          Everyone in the cost center whom no other role covers.
        </Text>
      ) : (
        <Field label="Who has it">
          <div className={styles.who}>
            {role.members.length > 0 && (
              <TagGroup
                aria-label={`Who has ${label}`}
                className={styles.tags}
                onDismiss={(_, data) =>
                  onChange({ ...role, members: role.members.filter((item) => `${item.kind}:${item.objectId}` !== data.value) })
                }
              >
                {role.members.map((item) => (
                  <Tag
                    key={`${item.kind}:${item.objectId}`}
                    value={`${item.kind}:${item.objectId}`}
                    dismissible
                    dismissIcon={{ 'aria-label': 'remove' }}
                    secondaryText={item.kind === 'group' ? 'Entra group' : 'Person'}
                  >
                    {item.name || item.objectId}
                  </Tag>
                ))}
              </TagGroup>
            )}
            <RoleMemberPicker role={role} onAdd={(member) => onChange({ ...role, members: [...role.members, member] })} />
          </div>
        </Field>
      )}
      <div className={styles.limits}>
        <Text weight="semibold">Each person&apos;s budget</Text>
        {role.limits.map((limit, at) => (
          <div key={limit.key} className={styles.limit}>
            <Input
              aria-label={`Amount ${at + 1} for ${label}`}
              type="number"
              min={0}
              step="any"
              value={limit.amount}
              onChange={(_, data) => setLimit(at, { amount: data.value })}
            />
            <Select aria-label={`Unit ${at + 1} for ${label}`} value={limit.unit} onChange={(_, data) => setLimit(at, { unit: data.value as BudgetUnit })}>
              <option value="usd">US dollars</option>
              <option value="tokens">tokens</option>
            </Select>
            <Select aria-label={`Period ${at + 1} for ${label}`} value={limit.period} onChange={(_, data) => setLimit(at, { period: data.value as BudgetPeriod })}>
              <option value="day">per day</option>
              <option value="week">per week</option>
              <option value="month">per month</option>
            </Select>
            <Button
              appearance="subtle"
              icon={<DeleteRegular />}
              aria-label={`Remove amount ${at + 1} for ${label}`}
              disabled={role.limits.length === 1}
              onClick={() => onChange({ ...role, limits: role.limits.filter((_, i) => i !== at) })}
            />
          </div>
        ))}
        {role.limits.length < 6 && (
          <Button
            size="small"
            appearance="subtle"
            icon={<AddRegular />}
            className={styles.start}
            aria-label={`Add another amount for ${label}`}
            onClick={() => onChange({ ...role, limits: [...role.limits, { ...newRole().limits[0]!, unit: 'tokens', period: 'day' }] })}
          >
            Add another amount
          </Button>
        )}
      </div>
    </fieldset>
  )
}

function RolePeople({ view }: { view: RoleBudgetsView }) {
  const notes = [
    view.uncovered > 0 && `${view.uncovered.toLocaleString()} ${view.uncovered === 1 ? 'person has' : 'people have'} no role, so no budget of their own here. Add a default role to cover them.`,
    view.unresolved > 0 && `MOSAIC couldn’t identify ${view.unresolved.toLocaleString()} ${view.unresolved === 1 ? 'caller' : 'callers'}, or read their groups, so it can’t judge them.`,
    view.people.some((person) => person.limits.some((limit) => limit.lowerBound)) && 'Some usage has no price, so people marked “at least” or “not priced” may have used more of their dollar budget than MOSAIC can show.',
    view.people.some((person) => person.limits.some((limit) => limit.bestEffort)) && 'Some calls go through a self-hosted gateway, which can lose some, so people marked “at least” may have used more than MOSAIC can show.',
    view.peopleTotal > view.people.length && `Showing the ${view.people.length} nearest their budgets, of ${view.peopleTotal.toLocaleString()}.`,
  ].filter(Boolean)
  return (
    <div className={styles.people}>
      <Text weight="semibold">
        People ({view.peopleTotal.toLocaleString()}) · {view.near} near · {view.over} over · {view.blocked} blocked
      </Text>
      {view.people.length === 0 ? (
        <Text className={styles.muted}>No one a role covers has used this cost center this month.</Text>
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table} aria-label="People and their budgets">
            <thead>
              <tr>
                <th scope="col">Person</th>
                <th scope="col">Role</th>
                <th scope="col">Used</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {view.people.map((person) => (
                <tr key={person.objectId}>
                  <th scope="row">
                    {person.name}
                    {person.detail && <span className={styles.detail}>{person.detail}</span>}
                  </th>
                  <td>{person.roleName}</td>
                  <td>
                    {person.limits.map((limit) => (
                      <span key={`${limit.unit}:${limit.period}`} className={styles.used}>
                        {roleUsedText(limit)}{' '}
                        <span className={styles.muted}>{PERIOD_LABELS[limit.period]}</span>
                      </span>
                    ))}
                  </td>
                  <td>
                    {person.level === 'ok' && person.limits.some((limit) => limit.lowerBound) ? (
                      <Badge appearance="tint" color="informative">Not fully priced</Badge>
                    ) : (
                      <Badge appearance="tint" color={budgetBadgeColor(person.level)}>
                        {person.level === 'warning' ? 'Nearly used up' : BUDGET_LEVEL_LABELS[person.level]}
                      </Badge>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {notes.map((note) => (
        <Text key={String(note)} size={200} className={styles.muted}>
          {note}
        </Text>
      ))}
      {view.gateways.some((item) => item.error) && (
        <MessageBar intent="warning" layout="multiline">
          <MessageBarBody>
            MOSAIC couldn’t update {view.gateways.filter((item) => item.error).map((item) => item.name).join(', ')}, which
            may still allow blocked people’s calls. It tries again at the next check.
          </MessageBarBody>
        </MessageBar>
      )}
    </div>
  )
}

/** A cost center's roles: what each person who holds one may use, beneath the shared budget. ADR 0033. */
export function RoleBudgets({ costCenterId }: { costCenterId: string }) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const queryKey = ['budgets', costCenterId, 'roles']
  const [drafts, setDrafts] = useState<RoleDraft[] | null>(null)
  const [action, setAction] = useState<BudgetAction>('continue')
  const [invalid, setInvalid] = useState<string | null>(null)
  const query = useQuery({ queryKey, queryFn: () => api.getRoleBudgets(costCenterId) })
  const view = query.data

  function edit(from: RoleBudgetsView | undefined) {
    setInvalid(null)
    setAction(from?.action ?? 'continue')
    setDrafts(from?.roles.length ? draftsFrom(from.roles) : [newRole(true)])
  }

  // Saving judges everyone at once, so a raised budget lifts its blocks in the same request.
  const save = useMutation({
    mutationFn: (roles: RoleDraft[]) => {
      const parsed = rolesFrom(roles)
      if (typeof parsed === 'string') throw new Error(parsed)
      return api.setRoleBudgets(costCenterId, { roles: parsed, action })
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKey, saved)
      setDrafts(null)
    },
  })
  const remove = useMutation({
    mutationFn: () => api.deleteRoleBudgets(costCenterId),
    onSuccess: async () => {
      setDrafts(null)
      await queryClient.invalidateQueries({ queryKey })
    },
  })

  function submit(event: FormEvent) {
    event.preventDefault()
    const parsed = rolesFrom(drafts ?? [])
    if (typeof parsed === 'string') {
      setInvalid(parsed)
      return
    }
    setInvalid(null)
    save.mutate(drafts ?? [])
  }

  function addRole() {
    // The default role is matched last, so it stays at the end of the list.
    setDrafts((current) => {
      const others = (current ?? []).filter((item) => !item.default)
      return [...others, newRole(), ...(current ?? []).filter((item) => item.default)]
    })
  }

  function move(index: number, by: -1 | 1) {
    setDrafts((current) => {
      if (!current) return current
      const next = [...current]
      const [item] = next.splice(index, 1)
      if (item) next.splice(index + by, 0, item)
      return next
    })
  }

  const failure = invalid ?? (save.isError ? save.error.message : remove.isError ? remove.error.message : null)
  const movable = drafts?.filter((item) => !item.default).length ?? 0
  return (
    <section className={styles.section} aria-label="Budgets by role">
      <div className={styles.heading}>
        <Title3 as="h2">Budgets by role</Title3>
        <Text className={styles.muted}>
          Optional. Give each person their own budget from their role, in dollars or tokens, per day, week or month.{' '}
          The shared budget above still covers everyone together, and whichever is reached first applies.
        </Text>
      </div>
      {failure && (
        <MessageBar intent="error" layout="multiline">
          <MessageBarBody>{failure}</MessageBarBody>
        </MessageBar>
      )}
      {query.isPending && <Loading label="Loading roles" />}
      {query.isError && <ErrorState error={query.error} />}
      {view && !drafts && (
        <>
          {view.notes.map((note) => (
            <MessageBar key={note} intent="warning" layout="multiline">
              <MessageBarBody>{note}</MessageBarBody>
            </MessageBar>
          ))}
          {view.roles.length === 0 ? (
            <EmptyState title="No roles">
              Only the shared budget applies. Add roles, such as Daily user and Engineer, to give each person an amount of
              their own.
            </EmptyState>
          ) : (
            <>
              <ul className={styles.summary} aria-label="Roles">
                {view.roles.map((role) => (
                  <li key={role.id}>
                    <span>
                      <strong>{role.name}</strong>
                      <span className={styles.detail}>
                        {role.default ? 'Everyone else' : role.members.map((item) => item.name || item.objectId).join(', ')}
                      </span>
                    </span>
                    <span className={styles.amounts}>
                      {role.limits.map((limit) => (
                        <span key={`${limit.unit}:${limit.period}`}>{roleLimitText(limit)}</span>
                      ))}
                    </span>
                  </li>
                ))}
              </ul>
              <Text size={200} className={styles.muted}>
                {view.action === 'block'
                  ? 'A person who reaches their budget is blocked under this cost center until it resets. Others keep working.'
                  : 'A person who reaches their budget sees a warning in the portal, and their calls continue.'}
              </Text>
              <RolePeople view={view} />
            </>
          )}
          <div className={styles.actions}>
            <Button appearance={view.roles.length ? 'secondary' : 'primary'} onClick={() => edit(view)}>
              {view.roles.length ? 'Edit roles' : 'Add roles'}
            </Button>
            {view.roles.length > 0 && (
              <Button appearance="subtle" className={styles.danger} disabled={remove.isPending} onClick={() => remove.mutate()}>
                Remove all roles
              </Button>
            )}
          </div>
        </>
      )}
      {drafts && (
        <form className={styles.form} aria-label="Roles" noValidate onSubmit={submit}>
          <Text size={200} className={styles.muted}>
            A person has the first role, from the top, that names them or a group they belong to.
          </Text>
          {drafts.map((role, index) => (
            <RoleFields
              key={role.id}
              role={role}
              index={index}
              count={movable}
              onChange={(next) => setDrafts((current) => current?.map((item) => (item.id === role.id ? next : item)) ?? null)}
              onMove={(by) => move(index, by)}
              onRemove={() => setDrafts((current) => current?.filter((item) => item.id !== role.id) ?? null)}
            />
          ))}
          <div className={styles.actions}>
            <Button icon={<AddRegular />} onClick={addRole} disabled={drafts.length >= 20}>
              Add role
            </Button>
            {!drafts.some((item) => item.default) && (
              <Button icon={<AddRegular />} onClick={() => setDrafts([...drafts, newRole(true)])} disabled={drafts.length >= 20}>
                Add default role
              </Button>
            )}
          </div>
          <Field label="When a person reaches their budget">
            <RadioGroup aria-label="When a person reaches their budget" value={action} onChange={(_, data) => setAction(data.value as BudgetAction)}>
              <Radio value="continue" label="Let their calls continue, and show a warning" />
              <Radio value="block" label="Block only that person under this cost center until the budget resets" />
            </RadioGroup>
          </Field>
          <Text size={200} className={styles.muted}>
            Blocks follow usage by 15 to 30 minutes, so a person can pass their budget before they&apos;re stopped, and a
            daily budget by the largest share. Apply each published resource once more for its gateway to block people.
          </Text>
          <div className={styles.actions}>
            <Button appearance="primary" type="submit" disabled={save.isPending || drafts.length === 0}>
              Save roles
            </Button>
            <Button onClick={() => { setDrafts(null); setInvalid(null); save.reset() }}>Cancel</Button>
          </div>
        </form>
      )}
    </section>
  )
}
