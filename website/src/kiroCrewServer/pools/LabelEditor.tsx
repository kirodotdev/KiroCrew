/**
 * Labels on a runner or a pool, set after it registered. A lease asks for labels
 * (`requires.labels`) and matches any of a runner's three kinds:
 *
 * - its tags, from what it reports (`os=`, `arch=`, `gpu`): shown, never edited;
 * - its pool's labels, edited on the pool: shown on a runner, never edited there;
 * - its own, edited here.
 *
 * The picker offers labels already in use on other runners and pools, so a
 * second runner gets the same spelling as the first.
 */
import { useState, type KeyboardEvent } from 'react'
import { Plus, X } from 'lucide-react'
import { Btn, IconButton, Input } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { Badge } from '../Badge'

const LABEL_RE = /^[a-z0-9][a-z0-9._=-]{0,62}$/
/** The keys a runner's facts already tag it with: a label of its own may not claim them. */
const TAG_KEYS = /^(os|arch)=|^gpu$/

export const normalLabel = (text: string) => text.trim().toLowerCase()
export const validLabel = (label: string) => LABEL_RE.test(label) && !TAG_KEYS.test(label)

export function LabelEditor({ id, value, onChange, tags = [], inherited = [], suggestions = [] }: {
  id: string
  value: string[]
  onChange: (labels: string[]) => void
  /** From the runner's facts. */
  tags?: string[]
  /** From the runner's pool. */
  inherited?: string[]
  suggestions?: string[]
}) {
  const [draft, setDraft] = useState('')
  const label = normalLabel(draft)
  const taken = new Set([...value, ...tags, ...inherited])
  const canAdd = validLabel(label) && !taken.has(label) && value.length < 32
  const add = (next: string) => {
    if (!validLabel(next) || taken.has(next)) return
    onChange([...value, next].sort())
    setDraft('')
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') { e.preventDefault(); if (canAdd) add(label) }
  }
  const offered = [...new Set(suggestions)].filter(s => validLabel(s) && !taken.has(s)).sort().slice(0, 12)

  return (
    <div className="flex flex-col gap-2" data-testid="label-editor">
      {(tags.length > 0 || inherited.length > 0 || value.length > 0) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {tags.map(t => (
            <Badge key={t} variant="aim" title={i18nT('kiroCrewServer.labels.tag_hint')} data-testid="runner-tag">{t}</Badge>
          ))}
          {inherited.map(l => (
            <Badge key={l} variant="muted" title={i18nT('kiroCrewServer.labels.pool_hint')} data-testid="pool-label">{l}</Badge>
          ))}
          {value.map(l => (
            <span key={l} className="inline-flex items-center gap-0.5 rounded-md border border-border bg-bg-elevated py-0.5 pl-2 pr-0.5 text-[12px] text-text-strong" data-testid="own-label">
              {l}
              <IconButton aria-label={i18nT('kiroCrewServer.labels.remove', { label: l })} onClick={() => onChange(value.filter(v => v !== l))}>
                <X size={12} aria-hidden="true" />
              </IconButton>
            </span>
          ))}
        </div>
      )}
      <div className="flex items-center gap-2">
        <Input
          id={id}
          value={draft}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={onKey}
          maxLength={63}
          className="min-w-0 flex-1"
          aria-invalid={draft.trim() !== '' && !validLabel(label)}
        />
        <Btn type="button" onClick={() => add(label)} disabled={!canAdd} data-testid="label-add">
          <Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.labels.add')}
        </Btn>
      </div>
      {offered.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" data-testid="label-suggestions">
          {offered.map(s => (
            <Btn key={s} type="button" onClick={() => add(s)} className="py-0.5 text-[12px]">
              <Plus className="lucide-inline" aria-hidden="true" />{s}
            </Btn>
          ))}
        </div>
      )}
    </div>
  )
}

/** Every label set on any runner or pool: what the picker offers. */
export function labelsInUse(runners: { labels: string[] }[] | undefined, pools: { settings?: { labels?: string[] } }[] | undefined): string[] {
  const out = new Set<string>()
  for (const r of runners ?? []) for (const l of r.labels) out.add(l)
  for (const p of pools ?? []) for (const l of p.settings?.labels ?? []) out.add(l)
  return [...out]
}
