import { queryClient } from '../../api/queryClient'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { memo, useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import type { ChatMessage } from '../../types'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import NoticeCard from './NoticeCard'
import {
  projectHookCommands,
  projectHooksClaudePrints,
  projectHooksTier,
  type ProjectHooksMeta,
} from './projectHooksNoticeMatch'

/** How often a blocked card asks the gateway again whether the file reads now. */
const BLOCKED_RECHECK_MS = 15_000

/** One plain sentence per refusal of `PUT /api/project-hooks/consent`, by its code. */
function refusalSentence(err: unknown): string {
  switch (apiErrorCode(err)) {
    case 'dashboard_owner_required':
      return i18nT('pages.chat.projectHooksNotice.err_owner')
    case 'project_hooks_consent_store_full':
      return i18nT('pages.chat.projectHooksNotice.err_full')
    case 'project_hooks_consent_write_failed':
      return i18nT('pages.chat.projectHooksNotice.err_write')
    case 'project_hooks_consent_invalid_body':
      return i18nT('pages.chat.projectHooksNotice.err_folder')
    case 'project_hooks_consent_changed':
      // The folder's KAS hooks changed between the row and the click; re-ask.
      return i18nT('pages.chat.projectHooksNotice.err_changed')
    case 'project_hooks_config_changed':
      // The config's bytes changed between the card being shown and the click. A reload
      // would re-render the SAME stale card; the fresh card comes from a new session, so
      // say to start a new chat in this folder, not to reload. Distinct from the KAS
      // hooks-changed message above.
      return i18nT('pages.chat.projectHooksNotice.err_config_changed')
    case 'project_hooks_config_blocked':
      // The config cannot be vouched for at all (too many files, oversize, unreadable);
      // no yes can cover it. The gateway's reason rides under Details.
      return i18nT('pages.chat.projectHooksNotice.err_blocked')
    case 'project_hooks_consent_stale':
      return i18nT('pages.chat.projectHooksNotice.err_stale')
    default:
      return i18nT('pages.chat.projectHooksNotice.err_other')
  }
}

/**
 * The notice with its Turn on / Turn off link and a read-only "Show commands"
 * list, so the owner can read each hook's event and command before choosing. The
 * click records the owner's choice for the folder in Crew; it applies from the
 * next message. Lazy-loaded by the renderer table (`app-sdk/messageRenderers.tsx`).
 */
/** The card's Show commands control and the read-only list it opens, both inside the
 *  card: the control sits beside Turn on, the list under the card's text. */
function useHookCommands(meta: ProjectHooksMeta) {
  const commands = projectHookCommands(meta)
  const [open, setOpen] = useState(false)
  if (commands.length === 0) return { control: null, list: null }
  const control = (
    <button
      type="button"
      data-testid="project-hooks-notice-show-commands"
      aria-expanded={open}
      className="whitespace-nowrap underline underline-offset-2 hover:text-text focus-visible:text-text"
      onClick={() => setOpen((o) => !o)}
    >
      {i18nT('pages.chat.projectHooksNotice.show_commands')}
    </button>
  )
  const list = open && (
    <ul className="space-y-1 text-[12px] text-muted" data-testid="project-hooks-notice-commands">
      {commands.map((h, i) => (
        <li key={i} className="min-w-0">
          <span className="font-medium">{h.when}</span>{' '}
          <code className="break-all whitespace-pre-wrap">{h.command}</code>
        </li>
      ))}
    </ul>
  )
  return { control, list }
}

function HistoryRow({ message }: { message: ChatMessage }) {
  const { control, list } = useHookCommands(message.meta as ProjectHooksMeta)
  return (
    <div data-testid="project-hooks-notice-history" className="contents">
      <NoticeCard content={String(message.content)} action={control} below={list} />
    </div>
  )
}

/**
 * One project-hooks row. Only the chat's newest one is *live*: it reads the folder
 * back, offers Turn on / Turn off and raises the blocked alert. An older row is plain
 * history of what the chat said then: its own text, no link, no alert, no read-back,
 * so a chat never holds two live cards or two alerts for one folder.
 */
export default memo(function ProjectHooksNotice({
  message,
  askAgent,
  live = true,
}: {
  message: ChatMessage
  /** Whether the failure notice may offer the agent hand-off, as on SpecHooksNotice. */
  askAgent: boolean
  /** Whether this is the chat's newest project-hooks row (`isNewestProjectHooksRow`). */
  live?: boolean
}) {
  useLanguageGeneration()
  if (!live) return <HistoryRow message={message} />
  return <LiveProjectHooksNotice message={message} askAgent={askAgent} />
})

function LiveProjectHooksNotice({ message, askAgent }: { message: ChatMessage; askAgent: boolean }) {
  const meta = message.meta as ProjectHooksMeta
  const { control: commandsControl, list: commandsList } = useHookCommands(meta)
  const folder = String(meta.project_hooks_folder)
  const chat = typeof meta.project_hooks_chat === 'string' ? meta.project_hooks_chat : ''
  const fingerprint = typeof meta.project_hooks_fingerprint === 'string' ? meta.project_hooks_fingerprint : ''
  // Which part of the folder's one choice this card reads back: the opencode / MiMo
  // project-config row sets `harness`; a KAS folder-hooks row leaves it unset (`kas`).
  // The tier this card reads back and writes on Turn on, so the owner's yes records ONLY
  // the fingerprint of the code this card showed (KAS hooks, Claude settings files, or
  // the harness project config), never another's.
  const cardTier = projectHooksTier(meta)
  // A Claude card answers for the files its row listed, not every file of the folder.
  const rowFiles = cardTier === 'claude' ? Object.keys(projectHooksClaudePrints(meta)).sort().join(',') : ''
  // The one backend a harness row speaks for, so the read-back reports that backend's
  // state when a folder holds both opencode and MiMo.
  const backend = typeof meta.project_hooks_backend === 'string' ? meta.project_hooks_backend : undefined
  // The digest of the config this card is showing, carried back on Turn on so a mid-air
  // edit re-asks instead of being approved unseen.
  const digest = typeof meta.project_hooks_digest === 'string' ? meta.project_hooks_digest : undefined
  // Non-empty when a HARNESS config cannot be vouched for at all (too many files,
  // oversize, unreadable): no yes can cover it, so the card shows the reason in its text
  // and omits the Turn-on action. Distinct from the KAS `blocked` state below, which is a
  // hook file that could not be read.
  const harnessBlocked = typeof meta.project_hooks_blocked === 'string' && meta.project_hooks_blocked !== ''
  const startedOn = meta.project_hooks !== 'off'
  const savedText = typeof meta.project_hooks_saved_text === 'string' ? meta.project_hooks_saved_text : ''
  const onText = typeof meta.project_hooks_on_text === 'string' ? meta.project_hooks_on_text : ''
  const blockedText =
    meta.project_hooks === 'blocked'
      ? String(message.content)
      : typeof meta.project_hooks_blocked_text === 'string'
        ? meta.project_hooks_blocked_text
        : ''
  const recordText = typeof meta.project_hooks_record_text === 'string' ? meta.project_hooks_record_text : ''
  // Blocked: on, but a hook file could not be read. Only Turn off, which unblocks.
  const [blocked, setBlocked] = useState(meta.project_hooks === 'blocked')
  // Blocked by Kiro Crew's own record of choices: no click can save, so no link;
  // the text names the file to delete.
  const [recordBlocked, setRecordBlocked] = useState(meta.project_hooks_record_blocked === true)
  // Whether the hooks are on now. Starts from the row, then follows the gateway's
  // own answer (read when the card opens and after each save), so a reloaded row
  // never shows the state it was written in; the opposite link always undoes it.
  const [isOn, setIsOn] = useState(startedOn)
  const enable = !isOn
  const held = useOwnerOnlyAction('project_code.trust', queryClient)
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | 'failed'>('idle')
  const [error, setError] = useState<{
    sentence: string
    raw: string
    report?: ErrorReport
  } | null>(null)
  // Each read and save takes a new number; a read answers only if no later read or
  // save started after it, so an older answer never undoes a newer change.
  const seq = useRef(0)
  const [readError, setReadError] = useState<{ report?: ErrorReport } | null>(null)
  const readBack = useCallback(async () => {
    const mine = ++seq.current
    try {
      const now =
        cardTier === 'harness'
          ? await api.getProjectHooksConsent(folder, cardTier, backend)
          : rowFiles
            ? await api.getProjectHooksConsent(folder, cardTier, undefined, rowFiles.split(','))
            : await api.getProjectHooksConsent(folder, cardTier)
      if (mine !== seq.current) return
      setIsOn(now.enabled === true || now.blocked === true)
      setBlocked(now.blocked === true)
      setRecordBlocked(now.blocked === true && now.record_blocked === true)
      setReadError(null)
    } catch (err) {
      if (mine !== seq.current) return
      // Unread: the card keeps what it last knew, and says it could not check.
      setReadError({ report: reportForError(err) })
    }
  }, [folder, cardTier, backend, rowFiles])
  useEffect(() => {
    void readBack()
  }, [readBack])
  // Blocked clears itself once the file reads again: while blocked the card asks
  // again on an interval and when the tab comes back, so no click is needed.
  useEffect(() => {
    if (!blocked) return
    const again = () => {
      if (document.visibilityState === 'visible') void readBack()
    }
    const timer = window.setInterval(again, BLOCKED_RECHECK_MS)
    window.addEventListener('focus', again)
    document.addEventListener('visibilitychange', again)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', again)
      document.removeEventListener('visibilitychange', again)
    }
  }, [blocked, readBack])
  const onClick = async () => {
    seq.current += 1
    setState('saving')
    setError(null)
    try {
      // Every card sends its own tier. A harness card also names its backend and, when
      // turning ON, the config digest its row showed (as a one-entry `prints` map, the
      // shape the sibling Claude card shares). A KAS card turning ON names the hooks
      // `fingerprint` its row was drawn from, so it never turns on hooks that changed
      // since (409). A Turn off needs no mid-air check. `chat` is the row's own chat, so
      // that chat does not repeat this click's result as a row.
      const opts: { prints?: Record<string, string>; backend?: string; chat?: string; fingerprint?: string } = {}
      if (cardTier === 'harness' && backend) {
        opts.backend = backend
        if (enable && digest) opts.prints = { [backend]: digest }
      }
      // A Claude card turning ON names the settings digests its row showed (409 once
      // a file differs).
      if (cardTier === 'claude' && enable) opts.prints = projectHooksClaudePrints(meta)
      if (chat) opts.chat = chat
      if (cardTier === 'kas' && enable && fingerprint) opts.fingerprint = fingerprint
      await api.setProjectHooksConsent(folder, enable, cardTier, opts)
      setIsOn(enable)
      setState('saved')
      void readBack()
    } catch (err) {
      // A plain sentence for the refusal; the gateway's own text goes under Details,
      // and the journaled report rides along so "Ask the agent" hands it over whole.
      setError({
        sentence: refusalSentence(err),
        raw: err instanceof Error && err.message ? err.message : String(err),
        report: reportForError(err),
      })
      setState('failed')
    }
  }
  const toggle = held ? (
    <span data-testid="project-hooks-notice-owner-only" className="text-muted">{i18nT('sharedCrew.owner_only')}</span>
  ) : (
    <button
      type="button"
      data-testid="project-hooks-notice-toggle"
      disabled={state === 'saving'}
      className="whitespace-nowrap underline underline-offset-2 hover:text-text focus-visible:text-text"
      onClick={onClick}
    >
      {i18nT(enable ? 'pages.webhooksPage.turn_on' : 'pages.webhooksPage.turn_off')}
    </button>
  )
  const saved = state === 'saved' && (
    <span data-testid="project-hooks-notice-saved" role="status" className="text-muted">
      {i18nT('pages.overview.agentCfgTab.saved')}
    </span>
  )
  const shownBlockedText = recordBlocked && recordText ? recordText : blockedText
  const showBlocked = blocked && shownBlockedText !== ''
  const blockedMessage = shownBlockedText.replace(/^\u2139\s*/, '')
  return (
    <>
      {/* One card in every state, so the row the owner just clicked stays the same
          notice. Blocked (a hook file could not be read, so the folder's tool calls
          are refused) changes its tone in place and draws the failed read as an
          ErrorNotice inside the card: announced as an alert, with the agent
          hand-off, and Turn off after it, the one way out. A HARNESS config that cannot
          be vouched for (`harnessBlocked`) shows its reason in the card text and omits
          Turn on, without the KAS blocked tone. */}
      <div data-testid={showBlocked ? 'project-hooks-notice-blocked' : undefined} className="contents">
        <NoticeCard
          tone={showBlocked ? 'blocked' : undefined}
          // The card says the state it is in now: the gateway's own text for the
          // other state once a save flipped it, its original text otherwise.
          content={
            showBlocked
              ? shownBlockedText
              : // A blocked row whose files read again: its text for the hooks running.
                meta.project_hooks === 'blocked' && isOn && onText
                ? onText
                : isOn !== startedOn && savedText
                  ? savedText
                  : message.content
          }
          body={
            showBlocked ? (
              <ErrorNotice
                variant="inline"
                // The card's own blocked glyph already marks the row.
                showIcon={false}
                message={blockedMessage}
                // The hand-off names the folder, which the row's relative path
                // does not, so the agent can say how to make the file readable.
                report={{
                  id: `project-hooks-blocked-${folder}`,
                  at: 0,
                  source: 'system',
                  message: blockedMessage,
                  route: window.location.pathname,
                  detail: folder,
                }}
                askAgent={askAgent}
                testId="project-hooks-notice-blocked-error"
                className="flex-wrap"
              />
            ) : undefined
          }
          action={
            <span className="inline-flex flex-wrap items-center gap-2">
              {!(showBlocked && recordBlocked) && !harnessBlocked && toggle}
              {commandsControl}
              {saved}
            </span>
          }
          below={commandsList}
        />
      </div>
      <ErrorNotice
        variant="inline"
        // The heading names what this card changes: a Claude card's settings files,
        // else the folder's project hooks.
        title={i18nT(
          cardTier === 'claude'
            ? 'pages.chat.projectHooksNotice.save_failed_claude'
            : 'pages.chat.projectHooksNotice.save_failed',
        )}
        message={state === 'failed' && error ? error.sentence : null}
        report={state === 'failed' && error ? error.report : undefined}
        askAgent={askAgent}
        testId="project-hooks-notice-error"
        className="mt-1"
      />
      <ErrorNotice
        variant="inline"
        message={readError && state !== 'failed' ? i18nT('pages.chat.projectHooksNotice.read_failed') : null}
        report={readError?.report}
        askAgent={askAgent}
        testId="project-hooks-notice-read-error"
        className="mt-1"
      />
      {state === 'failed' && error && (
        <details className="mt-1 text-[12px] text-muted" data-testid="project-hooks-notice-error-details">
          <summary className="cursor-pointer">{i18nT('pages.chat.projectHooksNotice.details')}</summary>
          <code className="break-all whitespace-pre-wrap">{error.raw}</code>
        </details>
      )}
    </>
  )
}
