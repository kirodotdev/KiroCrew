/**
 * What goes with the person's next request besides their words, one chip each
 * on a line under the field: the text selected in the app they are in, and the
 * document or page open there, by its name. The cross on a chip leaves it out.
 * *seen*: the face they are on is on screen, not held back for the window's room.
 * *foot*: at the foot of a run's card, in its field's column. They stand only on a face with the field, so the panel at rest shows none.
 */
import { useEffect } from 'react'
import { FileText, TextSelect, X } from 'lucide-react'
import { IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { actAs } from './desktopAgentActs'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

export function ContextChips({ panel, seen, foot = false }: { panel: DesktopAgentPanel; seen: boolean; foot?: boolean }) {
  const { context, leaveOut, noteContextSeen } = panel
  const id = context?.id
  // Once it is painted: a face that grows for its chips is held back before that.
  useEffect(() => {
    if (!id || !seen) return
    const frame = requestAnimationFrame(() => noteContextSeen(id))
    return () => cancelAnimationFrame(frame)
  }, [id, seen, noteContextSeen])
  const chips = [
    { part: 'selection', name: !context?.selection ? '' : context.cut ? i18nT('desktopAgent.panel.context_selection_cut') : i18nT('desktopAgent.panel.context_selection'), Icon: TextSelect },
    { part: 'document', name: context?.document ?? '', Icon: FileText },
  ] as const
  if (!context?.too_long && !chips.some(chip => chip.name)) return null
  return (
    <ul className={`m-0 flex w-0 min-w-full shrink-0 list-none flex-wrap gap-1 pt-0.5 pr-3 pb-2 ${foot ? 'pl-[calc(var(--da-words)-4px)]' : 'pl-(--da-slot)'}`} aria-label={i18nT('desktopAgent.panel.context')} data-testid="desktop-agent-context">
      {context?.too_long && <li className="inline-flex h-6 items-center text-[12px] text-muted" data-testid="desktop-agent-context-too-long">{i18nT('desktopAgent.panel.context_selection_too_long')}</li>}
      {chips.map(({ part, name, Icon }) => name && (
        <li key={part} className="inline-flex h-6 max-w-full min-w-0 items-center gap-1 rounded-full border border-border pr-0.5 pl-2 text-[12px] text-text" data-testid={`desktop-agent-context-${part}`}>
          <Icon size={12} className="shrink-0 text-muted" aria-hidden="true" />
          <span className="min-w-0 truncate" title={name}>{name}</span>
          <IconButton
            aria-label={i18nT('desktopAgent.panel.context_leave_out', { name })}
            title={i18nT('desktopAgent.panel.context_leave_out', { name })}
            {...actAs('leave-out', `${part} ${id}`)}
            onClick={() => leaveOut(part)}
            className="inline-flex size-5 shrink-0 items-center justify-center rounded-full p-0"
          >
            <X size={12} aria-hidden="true" />
          </IconButton>
        </li>
      ))}
    </ul>
  )
}
