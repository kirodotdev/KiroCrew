import React, { useState } from 'react'
import ErrorNotice from '../../../../components/ErrorNotice'

const button: React.CSSProperties = { borderRadius: 6, padding: '5px 12px', fontSize: 12 }

export interface ConfirmProblem {
  text: string
  /** Label of the one button that is left when another try can only end the same way. */
  closeOnly?: string
}

/**
 * The chat panel's question before it deletes something.
 *
 * It closes once *run* is through. When *run* returns a problem or throws, the
 * question stays open with its sentence, or with *failed*, so a refused deletion never
 * looks like a finished one. After a *closeOnly* problem it can only be closed.
 */
export function ConfirmDangerDialog({ title, desc, cancelLabel, confirmLabel, failed, run, onClose }: {
  title: string
  desc: string
  cancelLabel: string
  confirmLabel: string
  /** What to say when *run* throws. */
  failed: string
  /** Do it. Returns what to tell the user when only a part was done or it was refused. */
  run: () => Promise<ConfirmProblem | undefined>
  onClose: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<ConfirmProblem>()
  const confirm = async () => {
    setBusy(true)
    setProblem(undefined)
    let found: ConfirmProblem | undefined
    try {
      found = await run()
    } catch {
      found = { text: failed }
    }
    setBusy(false)
    if (found) setProblem(found)
    else onClose()
  }
  return (
    <div style={{
      position: 'fixed', inset: 0, zIndex: 1000,
      background: 'rgba(0,0,0,0.5)', display: 'flex', alignItems: 'center', justifyContent: 'center',
    }}>
      <div style={{
        background: 'var(--bg-elevated)', borderRadius: 10, padding: '16px 20px', width: 240,
        border: '1px solid var(--border)', boxShadow: '0 8px 24px var(--shadow)',
      }}>
        <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text)', marginBottom: 8 }}>{title}</div>
        <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 16, lineHeight: 1.4 }}>{desc}</div>
        {/* The panel loads no Tailwind, so the inline variant and a styled wrapper, as the
            failed send's notice in ChatPanel. */}
        {problem && (
          <div className="mochi-confirm-error" style={{ fontSize: 12, color: 'var(--danger)', marginBottom: 12, lineHeight: 1.4, overflowWrap: 'anywhere' }}>
            <style>{`.mochi-confirm-error svg{margin-right:4px;vertical-align:-2px;}`}</style>
            {/* No hand-off: it unmounts the panel, and the message the person typed into the
                composer behind this question and did not send would be lost. */}
            <ErrorNotice variant="inline" message={problem.text} askAgent={false} />
          </div>
        )}
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
          {/* The pressed button is gone after a closeOnly problem, so the one left takes the focus. */}
          <button key={problem?.closeOnly ?? ''} autoFocus={!!problem?.closeOnly} onClick={onClose} style={{
            ...button, background: 'var(--bg-input)', border: '1px solid var(--border)', color: 'var(--text)', cursor: 'pointer',
          }}>{problem?.closeOnly ?? cancelLabel}</button>
          {!problem?.closeOnly && <button disabled={busy} onClick={confirm} style={{
            ...button, background: 'var(--danger)', border: 'none', color: 'var(--danger-fg, #fff)', fontWeight: 600,
            cursor: busy ? 'wait' : 'pointer', opacity: busy ? 0.6 : 1,
          }}>{busy ? '...' : confirmLabel}</button>}
        </div>
      </div>
    </div>
  )
}
