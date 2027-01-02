import { useEffect, useRef, useState } from 'react'
import { FolderGit2 } from 'lucide-react'
import { motion } from 'framer-motion'

import { i18nT } from '../../i18n/t'
import { usePaneOnline } from '../../lib/offlineReading'
import { offlineProps } from '../../utils/offline'
import { Glass } from '../../components/Glass'
import { COMPOSER_RADIUS } from '../../components/composerRadius'
import ErrorNotice from '../../components/ErrorNotice'
import TruncatedText from '../../components/TruncatedText'

/** Card generations whose auto-apply already ran, so a remount (StrictMode, a
 *  pane switch and back) does not post the same move twice. */
const autoApplied = new Set<number>()

export interface ProjectSuggestionCardProps {
  /** The git repository the chat's first message named, resolved server-side. */
  path: string
  /** The card generation; pins the one auto-apply. */
  ts: number
  /** Auto-apply is on: the card moves the chat itself on mount, then offers Undo. */
  applied?: boolean
  /** Post `path` through the project route. Resolves to the failure message, or null. */
  onAccept: () => Promise<string | null>
  /** Post the birth project back. Resolves to the failure message, or null. */
  onUndo: () => Promise<string | null>
  /** Take the card away. The backend never offers it again. */
  onDone: () => void
}

/**
 * "Work in <path> from the next message?" — offered once, for a new chat still
 * on its default project whose first message named a git repository.
 *
 * Yes goes through the project pill's own route, so whatever the route refuses
 * (a background job running, a sensitive path, a folder that vanished) is shown
 * here and the card stays. The first turn already runs where the chat started:
 * a move lands from the next message, and the copy says so.
 *
 * With auto-apply on, the card posts the move itself when it first mounts and
 * then reads "Moved to <path>" with Keep and Undo.
 */
export default function ProjectSuggestionCard({ path, ts, applied = false, onAccept, onUndo, onDone }: ProjectSuggestionCardProps) {
  const paneOnline = usePaneOnline()
  const held = paneOnline ? {} : offlineProps(false, i18nT('utils.offline.switch_projects'))
  const [moved, setMoved] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const mounted = useRef(true)
  useEffect(() => () => { mounted.current = false }, [])

  const run = async (action: () => Promise<string | null>, onOk: () => void) => {
    setBusy(true)
    setError(null)
    const failure = await action()
    if (!mounted.current) return
    setBusy(false)
    if (failure) setError(failure)
    else onOk()
  }

  useEffect(() => {
    if (!applied || autoApplied.has(ts)) return
    autoApplied.add(ts)
    void run(onAccept, () => setMoved(true))
    // Once per card generation: `ts` is the generation, and the callbacks change identity on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [applied, ts])

  const accept = () => { if (paneOnline && !busy) void run(onAccept, onDone) }
  const undo = () => { if (paneOnline && !busy) void run(onUndo, onDone) }

  return (
    <motion.div
      className="w-full"
      initial={{ y: 6, opacity: 0 }}
      animate={{ y: 0, opacity: 1 }}
      exit={{ y: 4, opacity: 0 }}
      transition={{ duration: 0.25, ease: [0.2, 0.8, 0.2, 1] }}
    >
      <Glass
        variant="chip"
        radius={COMPOSER_RADIUS}
        className="glass-accent glass-shadow w-full flex flex-wrap items-center gap-x-2.5 gap-y-1.5 px-4 py-2 text-xs"
        role="complementary"
        aria-label={i18nT('components.projectSuggestionCard.project_suggestion')}
        data-testid="project-suggestion-card"
      >
        <FolderGit2 size={14} className="shrink-0" aria-hidden="true" style={{ color: 'var(--accent)' }} />
        <TruncatedText
          full={path}
          className="text-[12px] leading-tight flex-auto min-w-0 text-text"
          data-testid="project-suggestion-text"
        >
          {moved
            ? i18nT('components.projectSuggestionCard.moved_to', { path })
            : i18nT('components.projectSuggestionCard.work_in_prompt', { path })}
        </TruncatedText>
        <div className="flex items-center gap-1.5 shrink-0 ml-auto">
          <button
            onClick={moved ? onDone : accept}
            disabled={busy}
            {...(moved ? {} : held)}
            data-testid={moved ? 'project-suggestion-keep' : 'project-suggestion-accept'}
            className="px-2.5 py-1 rounded text-[11px] font-medium hover:brightness-110 transition disabled:opacity-40"
            style={{
              color: 'var(--accent)',
              background: 'color-mix(in srgb, var(--accent) 12%, transparent)',
              border: '1px solid color-mix(in srgb, var(--accent) 30%, transparent)',
            }}
          >
            {moved ? i18nT('components.projectSuggestionCard.keep') : i18nT('components.projectSuggestionCard.yes')}
          </button>
          <button
            onClick={moved ? undo : onDone}
            disabled={busy}
            {...(moved ? held : {})}
            data-testid={moved ? 'project-suggestion-undo' : 'project-suggestion-decline'}
            className="px-2.5 py-1 rounded text-[11px] transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-40"
            style={{ color: 'var(--muted)', border: '1px solid var(--border)' }}
          >
            {moved ? i18nT('components.projectSuggestionCard.undo') : i18nT('components.projectSuggestionCard.no')}
          </button>
        </div>
        {error && (
          <div className="basis-full min-w-0">
            <ErrorNotice nested variant="inline" impact="minor" message={error} read testId="project-suggestion-error" />
          </div>
        )}
      </Glass>
    </motion.div>
  )
}
