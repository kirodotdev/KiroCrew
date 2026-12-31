/**
 * The ONE state-to-icon mapping for a session that needs a specific human
 * action, shared by every surface that draws it.
 *
 * Two surfaces mark a session that is waiting on the person: the session list
 * (`SessionRow`, `compactTitleMarks`) and the session tab strips
 * (`SessionTabStrip`, `EmbedTabStrip`, and their `AllTabsMenu` rows). Each must
 * draw the SAME glyph for the same state, or a user who learns "shield means an
 * allow/deny is owed, question bubble means an answer is owed" on one surface
 * has to relearn it on the other. Keeping the glyph and its tone here, rather
 * than inline per surface, is what makes that impossible to get wrong — the
 * drift this module exists to prevent is exactly what a second copy would cause.
 *
 * Scope is deliberately the two states both surfaces name: an owed tool
 * `approval` and an unanswered `question`. Colour is never the only channel:
 * the glyph shape carries the meaning, and every caller supplies an accessible
 * name beside it (the tab's own `aria-label`, the row's label/tooltip).
 */
import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { MessageCircleQuestionMark, ShieldAlert } from 'lucide-react'

/** A state that needs a specific human action, distinct from mere work or unread. */
export type AttentionKind = 'approval' | 'question'

export interface AttentionIconSpec {
  /** The lucide glyph that identifies the action. */
  Icon: LucideIcon
  /** The glyph's colour, as a theme variable so it reads in every theme. */
  tone: string
}

/**
 * The glyph and tone for each attention state.
 *
 * `approval` is warn-coloured and a shield with an exclamation mark: an owed
 * allow/deny gate. It is an alert shield, not a check shield, because a check
 * mark reads as "done / approved", the opposite of "waiting on you", and a reader
 * who cannot see the warn tone gets only the shape. `question` is info-coloured
 * and a question bubble: the agent asked and the turn is parked on the answer.
 * This table is the single source of both choices.
 */
export const ATTENTION_ICON: Record<AttentionKind, AttentionIconSpec> = {
  approval: { Icon: ShieldAlert, tone: 'var(--warn)' },
  question: { Icon: MessageCircleQuestionMark, tone: 'var(--info)' },
}

/**
 * The attention glyph for `kind` at `px`, aria-hidden because every caller names
 * the reason in its own accessible text. `shrink-0` so it is never squeezed out
 * of a tight tab or row.
 */
export function attentionGlyph(kind: AttentionKind, px: number): ReactNode {
  const { Icon, tone } = ATTENTION_ICON[kind]
  return <Icon size={px} className="shrink-0" style={{ color: tone }} aria-hidden />
}
