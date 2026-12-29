import { SquareArrowOutUpRight } from 'lucide-react'
import { isEmbeddedPane } from '../../lib/embedded'
import { isElectron } from '../../lib/electron'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { OpenInEditor } from './useOpenInEditor'

/**
 * The paged diff's "Open in <editor>" action: a link, as the panel's ⋯ menu row
 * is. The desktop app refuses an in-window navigation to an editor scheme, so
 * there (and in an embedded pane) it opens as a new window, which the desktop
 * app confirms before handing it to the OS. `line` set: the compact per-hunk
 * form, an icon with the line number beside it; its label names the line.
 */
export default function OpenInEditorLink({ editor, line, compact = false }: {
  editor: OpenInEditor
  line: number
  compact?: boolean
}) {
  const href = editor.hrefAt(line)
  if (!href) return null
  const label = compact
    ? i18nT('components.largeDiff.open_line_in_editor', { line: fmtNumber(line, { useGrouping: false }), editor: editor.editorName })
    : i18nT('components.largeDiff.open_in_editor', { editor: editor.editorName })
  return (
    <a
      href={href}
      target={isElectron || isEmbeddedPane() ? '_blank' : undefined}
      rel="noopener noreferrer"
      title={label}
      aria-label={compact ? label : undefined}
      data-testid={compact ? 'large-diff-open-line' : 'large-diff-open-editor'}
      className={compact
        ? 'inline-flex items-center justify-center gap-1 h-[22px] px-1 rounded text-[11px] tabular-nums text-muted hover:text-text hover:bg-bg-hover shrink-0 no-underline'
        : 'inline-flex items-center gap-1.5 h-[26px] px-2 rounded-md border border-border text-[12px] text-text hover:bg-bg-hover hover:border-border-strong shrink-0 no-underline'}
    >
      <SquareArrowOutUpRight size={compact ? 13 : 12} aria-hidden />
      {compact ? <span aria-hidden>{fmtNumber(line, { useGrouping: false })}</span> : <span>{label}</span>}
    </a>
  )
}
