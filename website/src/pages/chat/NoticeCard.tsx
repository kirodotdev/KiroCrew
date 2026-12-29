import { Fragment, memo, type ReactNode } from 'react'
import { Ban, Info, TriangleAlert, type LucideIcon } from 'lucide-react'

import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

export type NoticeTone = 'info' | 'warn' | 'blocked'

/**
 * Some gateway notices bake a severity emoji into the message text itself
 * (ℹ️ empty-response self-heal, ⚠️ dropped queue message / throttled model,
 * ⛔ policy-blocked sub-agent text), where it renders off-baseline beside the
 * copy; others (model fallback) carry no prefix at all. The prefix is parsed
 * into a tone here and stripped — the icon renders as a proper lucide glyph in
 * the leading slot instead — which also cleans up history rows written by
 * older gateways without needing a migration. Only these three glyphs are
 * recognized: an unknown leading glyph is CONTENT and stays in the text, so a
 * broader emoji class can never silently eat meaning.
 *
 * Current gateways write the lead as a word (`Note:`, `Warning:`, `Blocked:`);
 * saved history keeps the glyph, so both spellings map to the same tone.
 */
const LEAD_RE = /^\s*(?:(\u2139|\u26A0|\u26D4)\uFE0F*|(Note|Warning|Blocked):)\s*/u
const WORD_TONE: Record<string, NoticeTone> = { Note: 'info', Warning: 'warn', Blocked: 'blocked' }

export function parseNotice(content: string): { tone: NoticeTone; text: string } {
  const raw = content ?? ''
  const m = LEAD_RE.exec(raw)
  if (!m) return { tone: 'info', text: raw }
  const tone: NoticeTone = m[2]
    ? WORD_TONE[m[2]]
    : m[1] === '\u2139' ? 'info' : m[1] === '\u26A0' ? 'warn' : 'blocked'
  return { tone, text: raw.slice(m[0].length) }
}

/** Severity announced to assistive tech; the stripped emoji was previously the
 * only accessible signal, so a visually-hidden label replaces it. Info stays
 * silent — a routine notice needs no severity call-out. */
function srSeverity(tone: NoticeTone): string {
  if (tone === 'warn') return i18nT('pages.chat.noticeCard.warning')
  if (tone === 'blocked') return i18nT('pages.chat.noticeCard.blocked')
  return ''
}

/** *text* with each line that is one of *commands* drawn as code on its own line, so no
 *  word or full stop of the sentence around it reads as part of it. *commands* are the
 *  lines the gateway itself wrote into the row (`meta.notice_commands`), so a line the
 *  row's other text carries is never drawn as one. With none, *text* is returned as is. */
export function withCommandLines(text: string, commands: readonly string[] = []): ReactNode {
  const own = new Set(commands)
  const lines = text.split('\n')
  if (!lines.some((line) => own.has(line))) return text
  return lines.map((line, i) => (
    <Fragment key={i}>
      {i > 0 && '\n'}
      {own.has(line) ? (
        <code className="font-mono text-text break-all" data-testid="notice-card-command">
          {line}
        </code>
      ) : (
        line
      )}
    </Fragment>
  ))
}

/** The command lines a notice row's meta names (`notice_commands`), else none. */
export function noticeCommands(meta: unknown): string[] {
  const value = (meta as { notice_commands?: unknown } | null | undefined)?.notice_commands
  return Array.isArray(value) ? value.filter((c): c is string => typeof c === 'string') : []
}

/**
 * Soft notice row ("the gateway did something routine on your behalf" — an
 * empty-response self-heal, a model fallback, a dropped queued message).
 *
 * Shares RecoveryCard's visual grammar — the same ring, background, radius,
 * padding step, 13px/leading-5 type and 13px lucide icon in a gap-2 leading
 * slot — because on the main chat transcript the two rows land stacked in the
 * same episode (an empty-response episode emits both) and must read as one
 * family, not two unrelated boxes. The severity split extends RecoveryCard's:
 * info keeps the muted glyph, warn gets the warning triangle, and blocked (a
 * policy denial) gets its own Ban glyph in the danger color, so a security
 * block is never dressed as a routine warning. Distinct glyph shapes also
 * carry the severity under forced-colors, where the tint does not survive.
 *
 * Unlike RecoveryCard's single-line truncated header, notice copy wraps, so
 * the row top-aligns and the icon is nudged onto the first line's vertical
 * center. The nudge is calc((1.25rem − 1em) / 2): leading-5 is a rem line box
 * while the glyph is 1em of the fixed 13px type, so a px constant would drift
 * under a non-16px root font-size.
 */
export default memo(function NoticeCard({
  content,
  tone: toneOverride,
  icon: iconOverride,
  body,
  action,
  below,
  commands,
}: {
  content: string
  tone?: NoticeTone
  /** A caller whose notice names a cause the tone alone does not show (a Stop
   *  the user pressed) may name the glyph; the tone and its colour are kept. */
  icon?: LucideIcon
  /** Copy the caller already built in the reader's language, drawn in place of
   *  `content`'s text; `content` still sets the tone from its leading glyph. */
  body?: ReactNode
  /** A small control that follows the copy on its last line, such as a
   *  Dismiss link. It wraps with the text, so a narrow column keeps it. */
  action?: ReactNode
  /** Content that belongs to the card but not to its sentence, such as a list a
   *  control in `action` opens: drawn inside the card, under the text. */
  below?: ReactNode
  /** The command lines the row's gateway text carries (`noticeCommands`): drawn as code. */
  commands?: readonly string[]
}) {
  // Language-generation subscription: this memo() boundary renders i18nT()
  // strings, so a language switch must invalidate it.
  useLanguageGeneration()
  const parsed = parseNotice(content)
  // A caller that already localized `content` (gatewayNotice.ts) has no emoji
  // to parse a tone from, so it names the severity directly.
  const tone = toneOverride ?? parsed.tone
  const text = parsed.text
  const Icon = iconOverride ?? (tone === 'blocked' ? Ban : tone === 'warn' ? TriangleAlert : Info)
  const severity = srSeverity(tone)
  return (
    <div
      className="self-center w-full max-w-full min-w-0 rounded-md ring-1 ring-inset forced-colors:border ring-border bg-card text-muted animate-scale-in"
      data-testid="notice-card"
      data-tone={tone}
    >
      <div className="flex items-start gap-2 px-3 py-2 min-w-0 text-[13px] leading-5">
        <Icon
          size={13}
          className={`lucide-inline shrink-0 mt-[calc((1.25rem-1em)/2)] ${
            tone === 'blocked' ? 'text-danger' : tone === 'warn' ? 'text-warn' : ''
          }`}
          aria-hidden="true"
        />
        {/* `whitespace-pre-line` keeps a multi-line notice (a Slack thread's first
            message, recorded above the reply) on its own lines instead of folding
            it into one paragraph. It collapses runs of spaces like the default,
            so a single-line notice renders identically. */}
        <span className="min-w-0 break-words whitespace-pre-line" data-testid="notice-card-text">
          {severity && <span className="sr-only">{severity} </span>}
          {body ?? withCommandLines(text, commands)}
          {action && <>{' '}{action}</>}
        </span>
      </div>
      {below && <div className="px-3 pb-2 pl-[2.1rem] min-w-0">{below}</div>}
    </div>
  )
})
