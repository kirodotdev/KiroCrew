import type { ReactNode, Ref, RefObject } from 'react'
import { useInRouterContext } from 'react-router-dom'
import { AppWindow, Bot } from 'lucide-react'

import { Dialog, DialogContent, DialogTitle } from '../../components/ui/dialog'
import InfoTip from '../../components/InfoTip'
import { SettingsLink } from '../../components/SettingsLink'
import { useDesktopAgentOffered } from '../../hooks/useDesktopAgent'
import { i18nT } from '../../i18n/t'
import { COMPUTER_USE_SETTING_ID, SCREENSHOTS_SETTING_ID, SETUP_STATUS_ID, type CardCaption } from './computerUseLiveCaption'
import { LiveBadge } from './liveCardShell'

/**
 * The pieces `ComputerUseLiveCard` and its full-screen sheet both draw: the app pill,
 * the picture (the live canvas, the relayed screenshot, or the empty state) and the
 * caption line under it. Read-only throughout: no piece takes a click to the desktop.
 */

/** What the card names the picture by: its app's display name alone, never a window
 *  title, and "Agent's window" when the picture names none. No word for the desktop:
 *  the picture is one window, never the whole screen. */
export function appLabel(app: string | null): string {
  return app || i18nT('components.computerUseLiveView.agents_window')
}

/** The header's pill, the browser card's address pill for a desktop app. */
export function AppPill({ app }: { app: string | null }) {
  const label = appLabel(app)
  return (
    <div className="flex min-w-0 flex-1 items-center gap-2 rounded-md border border-border bg-bg px-2.5 py-1 text-[13px]">
      <AppWindow size={13} aria-hidden="true" className="text-muted shrink-0" />
      <span className="font-medium text-text-strong truncate" title={label} data-testid="cu-live-app">{label}</span>
    </div>
  )
}

/** Which sub-agent drives the window. Beside the app's name where there is room; in a
 *  narrow card (its `@container`) on a line of its own, so neither is cut to nothing. */
export function AgentName({ name, first = false }: { name: string; first?: boolean }) {
  const label = agentLabel(name)
  return (
    <span className={`inline-flex min-w-0 w-full @md:w-auto @md:max-w-[50%] ${first ? 'order-first @md:order-none' : ''} items-center gap-1.5 text-[13px] font-medium text-text-strong`} title={label} data-testid="cu-live-agent">
      <Bot size={14} aria-hidden="true" className="text-muted shrink-0" />
      {/* The ended card's column is narrow beside its picture: two lines there. */}
      <span className={first ? 'truncate' : 'line-clamp-2 @md:line-clamp-1'}>{label}</span>
    </span>
  )
}

/** The words for that sub-agent: its own name after "Sub-agent", or that word alone. */
export function agentLabel(name: string): string {
  return name
    ? i18nT('components.computerUseLiveView.sub_agent_named', { name })
    : i18nT('components.computerUseLiveView.sub_agent')
}

/** The picture filling its box: the canvas the live stream paints (mounted always, so a
 *  frame can paint before it shows), else the relayed screenshot, else `empty`. */
export function DesktopPicture({ canvasRef, canvasTestId, canvas, relayFrame, onRelaySize, fit, old, empty }: {
  canvasRef: Ref<HTMLCanvasElement>
  canvasTestId: string
  /** The canvas holds the picture to show. */
  canvas: boolean
  relayFrame: string | null
  /** The relayed screenshot's size once it loads, so a box can take its ratio. */
  onRelaySize?: (size: { w: number; h: number }) => void
  /** `contain` letterboxes inside the box; `cover` fills a thumbnail from the top. */
  fit: 'contain' | 'cover'
  /** Nothing new can come until a person acts, so the picture is dimmed. */
  old: boolean
  empty: ReactNode
}) {
  const fill = `absolute inset-0 h-full w-full ${fit === 'cover' ? 'object-cover object-top' : 'object-contain'} ${old ? 'opacity-50' : ''}`
  const label = i18nT('components.computerUseLiveView.live_desktop_view')
  return (
    <>
      <canvas ref={canvasRef} aria-label={label} data-testid={canvasTestId} className={canvas ? fill : 'hidden'} />
      {canvas ? null : relayFrame ? (
        // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- `onLoad` is a resource event that reads the picture's size, not a user interaction, so it needs no keyboard equivalent.
        <img
          src={relayFrame}
          alt={label}
          className={fill}
          data-testid="cu-live-relayed"
          onLoad={onRelaySize && (e => onRelaySize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight }))}
        />
      ) : empty}
    </>
  )
}

/** The line under the picture: what the live view does, which picture shows and when it
 *  was taken while it is not live, and, for a view that is off or stopped because a
 *  switch went off, a link to that switch in Settings, flashed as a search hit is. The link
 *  names Computer Use when that is the switch, since it allows more than a live view, and
 *  screenshots when it is that one, which only the desktop agent's Mac app shows: anywhere
 *  else the line names that app. The lines for Screen Recording and Run check say what to
 *  do, so each is the link. The chat never turns the setting on itself. In a narrow card the
 *  row wraps, so the line keeps
 *  its words and the link and the time move under it. */
export function CaptionLine({ caption }: { caption: CardCaption }) {
  const { link } = caption
  const routed = useInRouterContext()
  const desktopAgent = useDesktopAgentOffered()
  const linked = link !== null && routed && (link !== SCREENSHOTS_SETTING_ID || desktopAgent)
  const step = linked && link === SETUP_STATUS_ID
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 px-3 py-1.5 border-t border-border text-[12px] text-muted">
      {caption.line !== null && !step && <span className="min-w-0" data-testid="cu-live-status">{caption.line}</span>}
      {linked && (
        <SettingsLink tab="computer-use" highlight={link} data-testid="cu-live-settings" className="min-w-0 underline underline-offset-2 hover:text-text focus-visible:text-text">
          {step ? caption.line : link === COMPUTER_USE_SETTING_ID
            ? i18nT('components.computerUseLive.turn_on_computer_use_in_settings')
            : link === SCREENSHOTS_SETTING_ID
              ? i18nT('components.computerUseLive.allow_screenshots_in_settings')
              : i18nT('components.computerUseLive.turn_on_in_settings')}
        </SettingsLink>
      )}
      {caption.link === SCREENSHOTS_SETTING_ID && !desktopAgent && (
        <span className="min-w-0" data-testid="cu-live-where">{i18nT('components.computerUseLive.allow_screenshots_in_mac_app')}</span>
      )}
      {caption.taken !== null && (
        <span className={caption.line === null ? undefined : 'ml-auto shrink-0 whitespace-nowrap'} data-testid="cu-live-time">
          {caption.taken}
        </span>
      )}
    </div>
  )
}

/** The big view: the browser card's full-screen sheet, holding the same picture. The
 *  live stream paints into this canvas while it is open (`canvasRef`), and the card's
 *  own canvas takes the last frame back when it closes. A Radix dialog: it owns the
 *  focus trap and Escape. Its focus restore would aim at the button that opened it,
 *  which left the card meanwhile, so the sheet hands focus to `returnFocus`. */
export function ComputerUseLiveSheet({ onClose, returnFocus, canvasRef, caption, relayFrame, live, oneLine, emptyLine, agent }: {
  onClose: () => void
  /** The card's button that takes keyboard focus once the sheet is closed. */
  returnFocus: RefObject<HTMLButtonElement>
  canvasRef: Ref<HTMLCanvasElement>
  caption: CardCaption
  relayFrame: string | null
  live: boolean
  /** No picture yet and the caption's line says all there is: it takes the
   *  picture's place and the caption line goes. */
  oneLine: boolean
  /** What the empty picture says instead of its own words (`EmptyPicture`'s `line`). */
  emptyLine?: string
  /** The sub-agent that drives the window, for a card of one. */
  agent?: string
}) {
  return (
    <Dialog open onOpenChange={o => { if (!o) onClose() }}>
      <DialogContent
        maxWidth={100_000}
        style={{
          maxHeight: '100dvh',
          width: '100vw',
          height: '100dvh',
          borderRadius: 0,
          border: 0,
          background: 'var(--bg)',
          paddingTop: 'env(safe-area-inset-top)',
          paddingBottom: 'var(--safe-area-bottom)',
        }}
        onCloseAutoFocus={e => {
          if (!returnFocus.current) return
          e.preventDefault()
          returnFocus.current.focus()
        }}
        data-testid="cu-live-sheet"
      >
        <DialogTitle className="sr-only">{i18nT('components.computerUseLiveView.live_desktop_view')}</DialogTitle>
        {/* The header row makes room for the dialog's close button. */}
        <div className="@container shrink-0">
          <div className="flex flex-wrap items-center gap-2 px-3 py-2 pr-12 border-b border-border min-h-[44px]">
            {live && <LiveBadge label={i18nT('pages.chat.browserLiveCard.live')} />}
            {agent !== undefined && <AgentName name={agent} first />}
            <AppPill app={caption.app} />
          </div>
        </div>
        <div className="relative flex-1 min-h-0 bg-bg">
          <DesktopPicture
            canvasRef={canvasRef}
            canvasTestId="cu-live-sheet-canvas"
            canvas={caption.canvas}
            old={caption.link === SETUP_STATUS_ID}
            relayFrame={relayFrame}
            fit="contain"
            empty={<EmptyPicture line={emptyLine} />}
          />
        </div>
        {!oneLine && <CaptionLine caption={caption} />}
      </DialogContent>
    </Dialog>
  )
}

/** No picture yet: say so, with an info tip beside it that a window with a password
 *  field is never shown, so the line reads as waiting and not as blocked. `line` says
 *  something else in its place, with no tip, such as when a stream another chat holds
 *  lets this one start, or that no picture can come. */
export function EmptyPicture({ line }: { line?: string } = {}) {
  return (
    <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-4 text-center text-[13px] text-muted" data-testid="cu-live-empty">
      <AppWindow size={18} aria-hidden="true" />
      {line !== undefined ? <span role="status">{line}</span> : (
        <span className="inline-flex items-center gap-1.5">
          <span role="status" data-testid="cu-live-empty-line">{i18nT('components.computerUseLiveView.no_picture_yet')}</span>
          <InfoTip text={i18nT('components.computerUseLiveView.password_windows_never_shown')} />
        </span>
      )}
    </div>
  )
}
