/**
 * The Share dialog's people box: type a name, an email or a group and the
 * server's people and groups come up to pick from (arrow keys and Enter, or a
 * click). An email nobody on the server matches is offered as itself, since the
 * server keeps it until that person first signs in. Several addresses pasted at
 * once are added together.
 *
 * Suggestions come from the server the share is on
 * (`GET /api/connected-servers/shares/people`, the server's `/directory`); none
 * come up until a server is known.
 */
import { useId, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Mail, UserRound, Users } from 'lucide-react'
import { api, type ConnectedServerFolderShare } from '../api/client'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { useImeGuard } from '../hooks/useImeGuard'
import { Btn, Input } from './ui'

export interface Person { type: ConnectedServerFolderShare['type']; id: string; label: string; detail?: string }

/** People typed into the box: split on commas, spaces or new lines; only addresses. */
export function emailsIn(text: string): string[] {
  return text.split(/[\s,;]+/).map(e => e.trim()).filter(e => /^[^@\s]+@[^@\s]+$/.test(e))
}

/** A group's name without its sign-in provider (`okta:design` reads `design`). */
export function groupLabel(id: string): string {
  return id.includes(':') ? id.slice(id.indexOf(':') + 1) || id : id
}

const same = (a: Person, b: Person) =>
  (a.type === b.type && a.id.toLowerCase() === b.id.toLowerCase()) ||
  (!!a.detail && a.detail.toLowerCase() === b.id.toLowerCase()) ||
  (!!b.detail && b.detail.toLowerCase() === a.id.toLowerCase())

export const isChosen = (chosen: Person[], p: Person) => chosen.some(c => same(c, p))

const SUGGEST_DELAY_MS = 150
const MAX_SHOWN = 8
/** The keys the box acts on; while a word is still being composed they belong to the IME. */
const ACTS = new Set(['ArrowDown', 'ArrowUp', 'Enter', 'Tab', ',', 'Escape'])

export function SharePeoplePicker({
  serverId,
  chosen,
  typed,
  onType,
  onAdd,
  disabled,
}: {
  serverId: string
  chosen: Person[]
  typed: string
  onType: (text: string) => void
  onAdd: (people: Person[]) => void
  disabled?: boolean
}) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  const fieldId = useId()
  const listId = useId()
  const [active, setActive] = useState(0)
  const query = useDebouncedValue(typed.trim(), SUGGEST_DELAY_MS)
  // Several addresses at once are a paste, not a search.
  const pasted = emailsIn(typed)
  const searching = query.length > 0 && pasted.length <= 1 && !!serverId
  const found = useQuery({
    queryKey: ['connected-servers', 'shares', 'people', serverId, query],
    queryFn: ({ signal }) => api.connectedServerSharePeople(serverId, query, signal),
    enabled: searching,
    staleTime: 30_000,
    retry: false,
  })
  const matches: Person[] = searching
    ? (found.data?.people ?? []).map(p => ({
        type: p.type,
        id: p.id,
        label: p.type === 'group' ? groupLabel(p.id) : p.name || p.email,
        detail: p.type === 'member' ? p.email : undefined,
      }))
    : []
  const typedEmail = pasted.length === 1 && pasted[0] === typed.trim() ? pasted[0] : ''
  const asTyped: Person[] = typedEmail && !matches.some(m => m.detail?.toLowerCase() === typedEmail.toLowerCase())
    ? [{ type: 'email', id: typedEmail, label: typedEmail }]
    : []
  const options = [...matches, ...asTyped].filter(o => !isChosen(chosen, o)).slice(0, MAX_SHOWN)
  const at = Math.min(active, Math.max(options.length - 1, 0))
  const open = options.length > 0

  const pick = (people: Person[]) => {
    const fresh = people.filter((p, i) => !isChosen(chosen, p) && !isChosen(people.slice(0, i), p))
    if (fresh.length) onAdd(fresh)
    onType('')
    setActive(0)
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (!ACTS.has(e.key)) return
    if (!ime.claimKey(e)) return
    if (e.key === 'ArrowDown' && open) {
      e.preventDefault()
      setActive((at + 1) % options.length)
    } else if (e.key === 'ArrowUp' && open) {
      e.preventDefault()
      setActive((at - 1 + options.length) % options.length)
    } else if (e.key === 'Enter' || e.key === 'Tab' || e.key === ',') {
      if (pasted.length > 1) {
        e.preventDefault()
        pick(pasted.map(id => ({ type: 'email' as const, id, label: id })))
      } else if (open && (e.key !== ',' || options[at].type === 'email')) {
        e.preventDefault()
        pick([options[at]])
      } else if (pasted.length === 1 && e.key !== 'Tab') {
        e.preventDefault()
        pick([{ type: 'email', id: pasted[0], label: pasted[0] }])
      }
    } else if (e.key === 'Escape' && typed) {
      // Clears the box; a second Escape closes the dialog.
      e.preventDefault()
      e.stopPropagation()
      onType('')
    }
  }

  return (
    <div>
      <label htmlFor={fieldId} className="block text-[12px] text-muted">
        {t('components.share.people')}
      </label>
      <Input
        id={fieldId}
        type="text"
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open ? `${listId}-${at}` : undefined}
        autoComplete="off"
        spellCheck={false}
        autoFocus
        disabled={disabled}
        value={typed}
        onChange={e => { onType(e.target.value); setActive(0) }}
        onKeyDown={onKey}
        {...ime.bindComposition<HTMLInputElement>()}
        className="mt-1 block w-full"
        placeholder={t('components.share.people_placeholder')}
        data-testid="share-people"
      />
      <div id={listId} role="listbox" aria-label={t('components.share.suggestions')} className={open ? 'mt-1 overflow-hidden rounded-lg border border-border' : 'hidden'} data-testid="share-suggestions">
        {options.map((o, i) => {
          const Icon = o.type === 'group' ? Users : o.type === 'email' ? Mail : UserRound
          return (
            <Btn
              key={`${o.type}:${o.id}`}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === at}
              type="button"
              tabIndex={-1}
              // Keeps the box focused, so typing goes on after a pick.
              onMouseDown={e => e.preventDefault()}
              onMouseEnter={() => setActive(i)}
              onClick={() => pick([o])}
              className={`!flex w-full !justify-start gap-2 !rounded-none !border-0 text-left ${i === at ? '!bg-bg-hover' : '!bg-transparent'}`}
              data-testid="share-suggestion"
            >
              <Icon size={14} className="shrink-0 text-muted" aria-hidden />
              <span className="truncate text-[13px] text-text-strong">
                {o.type === 'email' ? t('components.share.add_email', { email: o.id }) : o.label}
              </span>
              {o.detail && o.detail !== o.label && <span className="truncate text-[12px] text-muted">{o.detail}</span>}
            </Btn>
          )
        })}
      </div>
    </div>
  )
}
