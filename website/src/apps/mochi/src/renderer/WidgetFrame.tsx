/**
 * WidgetFrame — renders <mcwidget> HTML content in a sandboxed iframe.
 * Ported from the KiroCrew website/src/components/WidgetFrame.tsx.
 *
 * Security: iframe uses sandbox="allow-scripts" (null origin). The LLM content
 * cannot access parent DOM, cookies, or localStorage.
 *
 * The document is minted to a single-use `/sandbox-doc/` URL (useSandboxDoc),
 * the way the dashboard's widget frame loads, not set as `srcdoc`. A `srcdoc`
 * document inherits this window's script policy, which still allows inline
 * script; a fetched one runs only under its own `<meta>` policy and the URL's
 * sandbox header.
 */
import React, { useState, useRef, useEffect, useMemo, useCallback } from 'react'
import { api } from '../mochiApi'
import { buildSrcdoc, readThemeVars } from '../../../../lib/widgetSrcdoc'
import { useSandboxDoc } from '../../../../hooks/useSandboxDoc'
import { useFrameSrc } from '../../../../hooks/useFrameSrc'
import { useFrameAliveRecovery } from '../../../../hooks/useFrameAliveRecovery'

import ErrorNotice from '../../../../components/ErrorNotice'
import { i18nT } from '../../../../i18n/t'
import { ArrowUpRight, RotateCw } from 'lucide-react'
const MIN_HEIGHT = 60
const MAX_HEIGHT = 600

/**
 * Theme variables for the widget document, read off this window.
 *
 * Mochi's windows receive the core CSS *variables* (not component styles), so
 * the same names resolve here and the widget inherits the live theme.
 */

/** 'light' | 'dark', matching the attribute the dashboard and Mochi both set. */
function currentMode(): 'light' | 'dark' {
  return (document.documentElement.dataset.theme || '').includes('light') ? 'light' : 'dark'
}

interface WidgetFrameProps {
  html: string
  title?: string
}

export const WidgetFrame: React.FC<WidgetFrameProps> = ({ html, title = 'Widget' }) => {
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const [height, setHeight] = useState(160)
  // The core builder, NOT a local one. The port's copy pulled Tailwind from
  // public cdn.tailwindcss.com (and had to allow that origin in the iframe CSP),
  // so widget styling broke with no network and the desktop app fetched a
  // third-party script at render time; the core replaced that with a
  // same-origin runtime and has a test asserting the CDN is gone. It also
  // assembles the document through typed DOM APIs instead of concatenating the
  // model's HTML into a template literal.
  const srcdoc = useMemo(
    () => buildSrcdoc({
      html,
      themeVars: readThemeVars(),
      mode: currentMode(),
      includeHeightReporter: true,
      // This frame (and the popout window that reuses this document) is
      // sandbox="allow-scripts" with no allow-popups, so a target="_blank"
      // rewrite would be a blocked popup, not an external open.
      rewriteBareLinks: false,
      // Answers the host's ping, so a reload onto the spent url is re-minted.
      aliveReply: true,
    }),
    [html],
  )
  const { url, failed: mintFailed, pending: mintPending, retry: retryMint } = useSandboxDoc(srcdoc)
  // Later documents replace the first in place (hooks/useFrameSrc.ts).
  const frameSrc = useFrameSrc(iframeRef, url)
  // The browser can reload this frame by itself onto its spent url: re-mint when
  // the document stops answering (the sandbox grants scripts).
  useFrameAliveRecovery(iframeRef, url, true, retryMint)

  useEffect(() => {
    const handler = (e: MessageEvent) => {
      if (!iframeRef.current || e.source !== iframeRef.current.contentWindow) return
      if (e.data?.type === 'mc-widget-height' && typeof e.data.height === 'number') {
        const h = Math.min(Math.max(e.data.height, MIN_HEIGHT), MAX_HEIGHT)
        setHeight(h)
      }
    }
    window.addEventListener('message', handler)
    return () => window.removeEventListener('message', handler)
  }, [])

  // The pop-out's document could not be minted, so nothing opened.
  const [popoutFailed, setPopoutFailed] = useState(false)
  const openExternal = useCallback(() => {
    // Opens a blob: host page in a browser tab (blob: URLs don't work with
    // shell.openExternal); the widget inside it is minted to its own URL first.
    setPopoutFailed(false)
    void api?.openWidgetExternal?.(srcdoc, title).then((opened) => { if (!opened) setPopoutFailed(true) })
  }, [srcdoc, title])

  return (
    <div style={{
      borderRadius: 8, border: '1px solid var(--border)',
      overflow: 'hidden', margin: '6px 0', background: 'var(--bg-elevated)',
    }}>
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        padding: '4px 8px', borderBottom: '1px solid var(--border)',
        fontSize: 11, color: 'var(--text-muted)',
      }}>
        <span style={{ fontWeight: 500 }}>{title}</span>
        {/* Inline styles: this window loads no Tailwind. No hand-off: the
            panel's composer below may hold an unsent draft. */}
        {popoutFailed && <span style={{ marginLeft: 'auto', marginRight: 6, paddingLeft: 8, color: 'var(--danger)' }}>
          <ErrorNotice
            variant="inline"
            message={i18nT('components.widgetFrame.popout_failed')}
            askAgent={false}
            onDismiss={() => setPopoutFailed(false)}
          />
        </span>}
        <button onClick={openExternal} style={{
          background: 'none', border: 'none', color: 'var(--text-muted)',
          fontSize: 10, cursor: 'pointer', padding: '2px 4px', borderRadius: 3,
        }}
          title={i18nT('apps.mochi.widget.open_in_browser')}
          aria-label={i18nT('apps.mochi.widget.open_in_browser')}
        ><ArrowUpRight size={11} /></button>
      </div>
      {/* A refused mint. Inline variant inside an inline-styled wrapper, as the
          panel's other notices do: this window loads no Tailwind, so the colour
          and size come from the wrapper by inheritance. */}
      {mintFailed && <div style={{
        display: 'flex', alignItems: 'center', gap: 12,
        padding: '8px 12px', fontSize: 12,
      }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', color: 'var(--danger)' }}>
          {/* No hand-off: this widget renders inside the Mochi chat panel, whose
              composer text and pending attachments live only in ChatPanel's local
              state, and the hand-off navigates away and would discard that
              unsent draft. */}
          <ErrorNotice variant="inline" message={i18nT('components.widgetFrame.could_not_render')} />
        </span>
        <button type="button" onClick={retryMint} disabled={mintPending} style={{
          display: 'inline-flex', alignItems: 'center', gap: 4,
          background: 'none', border: '1px solid var(--border)', borderRadius: 4,
          color: 'var(--text)', fontSize: 12, padding: '2px 8px',
          cursor: mintPending ? 'default' : 'pointer',
        }}><RotateCw size={12} aria-hidden />{i18nT('components.widgetFrame.retry')}</button>
      </div>}
      {/* While the URL is in flight, hold the box so the row does not jump. */}
      {!url && !mintFailed && <div aria-hidden style={{ height }} />}
      {url && <iframe
        ref={iframeRef}
        src={frameSrc}
        sandbox="allow-scripts"
        // NO clipboard-write delegation here, deliberately. These frames host
        // agent-generated HTML whose scripts run on load, so a delegated
        // permission would let one overwrite the user's clipboard with no Copy
        // action at all. Copying still works: lib/widgetSrcdoc.ts injects an
        // execCommand fallback that a real button press satisfies and a
        // gesture-less on-load script does not.
        style={{
          width: '100%',
          height,
          border: 'none',
          background: '#fff',
          display: 'block',
          // Same compositing promotion every sandbox-doc frame carries (see the
          // dashboard WidgetFrame): an engine can lay this document out, run its
          // scripts and report a correct height while never rasterizing it,
          // which presents as an empty box rather than an error. Promoting the
          // frame to its own layer is the one remedy that needs no timing.
          transform: 'translateZ(0)',
        }}
        title={title}
      />}
    </div>
  )
}

/**
 * Extract <mcwidget> blocks from raw message text.
 * Returns segments: either plain text or widget objects.
 */
export interface WidgetSegment {
  type: 'text' | 'widget'
  content: string
  title?: string
}

const WIDGET_RE = /<mcwidget(?:\s+title="([^"]*)")?>([\s\S]*?)<\/mcwidget>/g

export function parseWidgets(raw: string): WidgetSegment[] {
  const segments: WidgetSegment[] = []
  let lastIdx = 0
  WIDGET_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = WIDGET_RE.exec(raw)) !== null) {
    const before = raw.slice(lastIdx, match.index)
    if (before.trim()) segments.push({ type: 'text', content: before })
    segments.push({ type: 'widget', content: match[2].trim(), title: match[1] || i18nT('apps.mochi.widget.untitled') })
    lastIdx = match.index + match[0].length
  }
  const after = raw.slice(lastIdx)
  if (after.trim()) segments.push({ type: 'text', content: after })
  return segments
}

/** Check if text contains any complete mcwidget tag. */
export function hasWidgets(raw: string): boolean {
  WIDGET_RE.lastIndex = 0
  return WIDGET_RE.test(raw)
}
