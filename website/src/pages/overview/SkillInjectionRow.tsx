import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { api } from '../../api/client'
import { Toggle } from '../../components/ui'
import { fmtBytes, fmtCompact } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { Skill } from '../../types'

/** A skill only carries injection cost when a trigger can fire it, so the
 *  control is meaningless for a pinned (`always: true`) skill — the matcher
 *  skips those entirely — and for sources the dashboard cannot write.
 *
 *  `owned === false` is the backend's own write predicate: a skill reached
 *  through `skills.extra_paths` still reports `source: 'kirocrew'`, but
 *  `set_inject_on_trigger` refuses to rewrite it. Gating on the reported
 *  writability, not on source alone, is what keeps the UI from offering a
 *  toggle that always fails. */
const canControlInjection = (s: Skill) =>
  s.source === 'kirocrew' && !s.always && s.owned !== false

/** The full-content-vs-pointer control for one skill, with the cost that makes
 *  the choice informed.
 *
 *  Applies immediately on flip and refetches, matching the poolable-MCP-server
 *  row rather than the surrounding Edit/Save flow: it is a single boolean whose
 *  new state is visible at once and whose undo is one more click.
 *
 *  Rendered only for a skill the matcher can actually fire and the dashboard can
 *  write — see `canControlInjection`. */
export default function InjectionRow({ skill }: { skill: Skill }) {
  const qc = useQueryClient()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (!canControlInjection(skill)) return null

  const inject = skill.inject_on_trigger !== false
  const size = skill.size_bytes ?? 0
  const deliveries = skill.deliveries ?? null
  const spent = deliveries !== null && size ? deliveries * size : null

  const flip = async (next: boolean) => {
    setError(null)
    setPending(true)
    try {
      await api.setSkillInjectOnTrigger(skill.key, next)
    } catch {
      setError(i18nT('pages.overview.skillsTab.injection_update_failed'))
      setPending(false)
      return
    }
    // Await the refetch before clearing pending: invalidateQueries resolves once
    // the active query has refetched, and releasing the control earlier would
    // briefly render the stale value as interactive.
    await Promise.all([
      qc.invalidateQueries({ queryKey: ['skills'] }),
      qc.invalidateQueries({ queryKey: ['skill-tree', skill.key] }),
      qc.invalidateQueries({ queryKey: ['skill-file', skill.key] }),
    ])
    setPending(false)
  }

  return (
    <div className="px-4 py-2.5 border-b border-border shrink-0">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[13px] text-text">
            {i18nT('pages.overview.skillsTab.inject_full_content_on_match')}
          </div>
          <div className="text-[11px] text-muted mt-0.5">
            {inject
              ? i18nT('pages.overview.skillsTab.injection_on_help')
              : i18nT('pages.overview.skillsTab.injection_off_help')}
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {pending && <Loader2 size={14} className="animate-spin text-accent" />}
          <Toggle
            checked={inject}
            onChange={flip}
            disabled={pending}
            label={i18nT('pages.overview.skillsTab.inject_full_content_on_match')}
          />
        </div>
      </div>
      <div className="mt-2 text-[11px] text-muted font-mono">
        {deliveries === null
          ? i18nT('pages.overview.skillsTab.size_no_deliveries', { size: fmtBytes(size) })
          : i18nT(
              inject
                ? 'pages.overview.skillsTab.cost_line'
                : 'pages.overview.skillsTab.cost_line_frozen',
              {
                size: fmtBytes(size),
                deliveries: String(deliveries),
                chars: fmtCompact(spent ?? 0),
              },
            )}
      </div>
      {error && <div className="text-[11px] text-danger mt-1.5">{error}</div>}
    </div>
  )
}
