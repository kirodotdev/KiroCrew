import { useState } from 'react'
import { Zap } from 'lucide-react'
import { api } from '../api/client'

import { useConfirm } from './ConfirmDialog'
import { fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'

export default function RestartButton({ label, onRestarted, quiet = false }: {
  /** Names what restarts, where nothing beside the button says it. */
  label?: string
  /** Every open chat now runs the saved config. */
  onRestarted?: () => void
  /** A plain button, where nothing waits for a restart. */
  quiet?: boolean
} = {}) {
  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  const name = label ?? i18nT('components.restartButton.apply_restart')
  const [restarting, setRestarting] = useState(false)
  const [ok, setOk] = useState('')
  const [err, setErr] = useState('')

  const restart = async () => {
    if (confirmOpen) return
    // The reassurance lives at the moment of the click, not only in a hover
    // title: "Restart" reads as breaking something in progress, and a reader
    // who will not press it never gets a saved template change into a running
    // chat. The confirm says what stays (chats, history), that a running reply
    // finishes first, and what does not wait, before anything happens.
    if (await confirm({
      title: name,
      body: i18nT('components.restartButton.confirm'),
      confirmLabel: name,
      danger: false,
    }) !== true) return
    setRestarting(true)
    setErr('')
    setOk('')
    try {
      const res = await api.restartSessions()
      // The sessions DID restart, but a failed reconcile means they restarted
      // against a config that may not match the sources — reporting "config
      // applied" there would be the exact lie this button exists to avoid.
      // Both can fail in one restart: one sentence says so, and a server list
      // the gateway could not read leaves the names out rather than show "()".
      const syncFailed = res?.mcp_sync_ok === false
      const names = fmtList(res?.mcp_not_restarted ?? [], { style: 'narrow' })
      let failure = ''
      if (res?.mcp_broker_restarted === false) {
        if (syncFailed) {
          failure = names
            ? i18nT('components.restartButton.sessions_restarted_but_mcp_sync_and_broker_failed', { names })
            : i18nT('components.restartButton.sessions_restarted_but_mcp_sync_and_broker_failed_unnamed')
        } else {
          failure = names
            ? i18nT('components.restartButton.sessions_restarted_but_mcp_broker_failed', { names })
            : i18nT('components.restartButton.sessions_restarted_but_mcp_broker_failed_unnamed')
        }
      } else if (syncFailed) {
        failure = i18nT('components.restartButton.sessions_restarted_but_mcp_sync_failed')
      }
      if (failure) {
        setErr(failure)
      } else {
        setOk(i18nT('components.restartButton.sessions_restarted_config_applied'))
        onRestarted?.()
        // Success is a passing confirmation, so it clears itself. A failure
        // stays until dismissed or the next attempt: an error that vanishes
        // after five seconds is one the reader may never have seen.
        setTimeout(() => setOk(''), 5000)
      }
    } catch (e: unknown) {
      // Lead with the page's own sentence and keep the server's reason after
      // it: a bare "restart refused: …" reads as a log line, not as an answer.
      setErr(
        e instanceof Error
          ? i18nT('components.restartButton.restart_failed_because', { reason: e.message })
          : i18nT('components.restartButton.restart_failed'),
      )
    } finally {
      setRestarting(false)
    }
  }

  return (
    // `flex-wrap` + the notice's `basis-full`: a failure gets its own row under
    // the hint and the button instead of squeezing both into two-line wraps
    // inside the Connections header band (the ok tick is one short line and
    // stays beside the button).
    <div className="flex flex-wrap items-center justify-end gap-2">
      {confirmDialog}
      {ok && <span className="text-[13px] animate-rise text-ok">{ok}</span>}
      {/* No hand-off: the failure goes through ErrorNotice like every other error the user
          sees, so the journal lookup applies; `inline` because this sits in a
          header row, not at the top of a panel. The agent hand-off stays at
          ErrorNotice's default (off): it navigates to the chat, which unmounts
          the page this button sits in, and the Connections header sits above
          an editable MCP server form. */}
      <div className="order-last basis-full empty:hidden">
        <ErrorNotice
          message={err}
          variant="inline"
          onDismiss={() => setErr('')}
          testId="restart-button-error"
        />
      </div>
      <button
        onClick={restart}
        disabled={restarting}
        title={i18nT('components.restartButton.apply_restart_hint')}
        className={`group relative inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-[13px] font-semibold font-body cursor-pointer transition-all duration-300 overflow-hidden ${
          quiet ? 'border border-border bg-transparent text-text hover:border-border-strong hover:bg-bg-hover disabled:cursor-wait disabled:opacity-60' : restarting
            ? 'border-none bg-accent/60 text-accent-fg/80 cursor-wait'
            : 'border-none bg-gradient-to-r from-accent to-accent-hover text-accent-fg shadow-[0_2px_8px_var(--accent-glow)] hover:shadow-[0_4px_20px_var(--accent-glow)]'
        }`}
      >
        {restarting && <span className="absolute inset-0 bg-gradient-to-r from-transparent via-white/20 to-transparent animate-shimmer" />}
        <span className={`transition-transform duration-300 ${restarting ? 'animate-spin' : 'group-hover:rotate-12'}`}><Zap className="lucide-inline" /></span>
        {restarting
          ? <span>{i18nT('components.restartButton.restarting')}</span>
          : <span>{name}</span>
        }
      </button>
    </div>
  )
}
