/**
 * The cards the remote-crew viewport shows about a pane it cannot load as-is:
 * the "open the dashboard on localhost" card for a non-loopback origin with no
 * relay, and the reconnect card for a relayed pane whose capability reached its
 * one-hour hard deadline. Split out of InstancesViewport to keep it under the
 * file-size cap.
 */
import { useState, type CSSProperties, type ReactNode } from 'react'
import { AlertTriangle, ChevronDown, ChevronUp } from 'lucide-react'

import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import InstanceTabBar from './InstanceTabBar'
import { Btn } from './ui'
import { ConfigSetCommandRow } from './settingRef/CopyCommandButton'
import type { PodCommandPaths } from '../api/client/instances'
import type { SignInFront } from '../api/signInFront'

/** Full-pane card: this pane needs a loopback dashboard address. Behind a front
 *  that signs in every request (`front` is `signin`) the relay cannot load a pane,
 *  so the card names the localhost route instead of the steps that turn it on. `pod`
 *  names the pod this dashboard is, so the command sets the relay there. */
export function NonLoopbackCard(
  { name, front, pod, podPaths, dragStrip, stripInsetStyle }:
  { name: string; front?: SignInFront | null; pod?: string; podPaths?: PodCommandPaths | null; dragStrip: ReactNode; stripInsetStyle?: CSSProperties },
) {
  const signIn = front === 'signin'
  return (
    <div className="absolute inset-0 flex flex-col bg-bg">
      {dragStrip}
      {/* Escape hatch, same as the other panels: while a remote tab is active the
          local header is display:none, so this strip is the only way back to
          Local or another instance. */}
      <InstanceTabBar variant="strip" style={stripInsetStyle} />
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="max-w-md w-full flex flex-col items-center gap-3 text-center">
          <AlertTriangle size={28} className="text-[var(--danger)]" />
          <div className="text-sm font-medium text-text">{name}</div>
          <div className="text-xs text-muted">
            {signIn
              ? i18nT('components.instancesViewport.pane_relay_signin_front')
              : i18nT('components.instancesViewport.pane_needs_loopback_origin')}
          </div>
          <div className="text-xs text-muted">
            {signIn
              ? i18nT('components.instancesViewport.pane_relay_signin_front_how')
              : i18nT('components.instancesViewport.pane_relay_enable_what')}
          </div>
          {/* Two steps, named for the machine they run on: the card is often read
              on a phone, so "this computer" would point at the wrong one. The
              setting is set from the command line (Settings lists it read-only),
              so the first step carries the command itself, with its copy button. */}
          {!signIn && (
            <ol className="w-full text-left text-xs text-muted list-decimal pl-5 flex flex-col gap-2">
              <li>
                <div>{i18nT('components.instancesViewport.pane_relay_enable_step_run')}</div>
                <div className="mt-1.5 text-text">
                  <ConfigSetCommandRow configKey="instances.pane_relay" schemaType="boolean" pod={pod} podPaths={podPaths} />
                </div>
              </li>
              <li>{i18nT('components.instancesViewport.pane_relay_enable_step_reload')}</li>
            </ol>
          )}
        </div>
      </div>
    </div>
  )
}

/** Full-pane card: the relay refused this pane (the remote runs another version,
 *  its forward is down). Says why, through ErrorNotice, and offers Retry. */
export function RelayMintErrorCard(
  { name, error, onRetry, onHandoff, dragStrip, stripInsetStyle }:
  {
    name: string
    error: string
    onRetry: () => void
    onHandoff: () => void
    dragStrip: ReactNode
    stripInsetStyle?: CSSProperties
  },
) {
  return (
    <div className="absolute inset-0 flex flex-col bg-bg">
      {dragStrip}
      <InstanceTabBar variant="strip" style={stripInsetStyle} />
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="max-w-md w-full flex flex-col items-center gap-3 text-center">
          <AlertTriangle size={28} className="text-[var(--danger)]" />
          <div className="text-sm font-medium text-text">{name}</div>
          <div className="text-xs text-muted">{i18nT('components.instancesViewport.relay_pane_unavailable')}</div>
          {/* askAgent: the card holds no draft, so the hand-off loses nothing.
              `onHandoff` leaves the remote tab: this card covers the local chat
              the hand-off opens, so without it the chat stays hidden. */}
          <ErrorNotice
            className="w-full text-left text-xs"
            message={error}
            testId="instances-viewport-relay-mint-error"
            askAgent
            onHandoff={onHandoff}
            actions={<Btn onClick={onRetry}>{i18nT('components.instancesViewport.relay_pane_retry')}</Btn>}
          />
        </div>
      </div>
    </div>
  )
}

/**
 * A small card at the top right of a relayed pane whose capability hit its hard
 * deadline. The pane is left in place and the card covers neither its composer
 * nor its rail, so unsent text stays in view and can still be copied;
 * reconnecting loads a new capability URL, which replaces the document.
 */
export function RelayReconnectBar({ onReconnect }: { onReconnect: () => void }) {
  // One card that folds to its title and Reconnect button and opens again: the
  // explanation (which says unsent text is lost) is never removed, only hidden,
  // and the fold animates in place unless the person asked for reduced motion.
  const [folded, setFolded] = useState(false)
  const toggleLabel = i18nT(folded
    ? 'components.instancesViewport.relay_pane_expired_show'
    : 'components.instancesViewport.relay_pane_expired_hide')
  return (
    <div
      role="status"
      className="absolute top-3 right-3 max-w-sm flex flex-wrap items-center gap-3 rounded-lg border border-border bg-bg p-3 shadow-lg"
    >
      <div className="flex-1 min-w-0">
        <div className="text-sm font-medium text-text">
          {i18nT('components.instancesViewport.relay_pane_expired')}
        </div>
        <div
          id="relay-reconnect-details"
          className="grid transition-[grid-template-rows] duration-200 ease-out motion-reduce:transition-none"
          style={{ gridTemplateRows: folded ? '0fr' : '1fr' }}
        >
          <div className="overflow-hidden text-xs text-muted" aria-hidden={folded}>
            {i18nT('components.instancesViewport.relay_pane_expired_how')}
          </div>
        </div>
      </div>
      <Btn primary onClick={onReconnect}>
        {i18nT('components.instancesViewport.relay_pane_reconnect')}
      </Btn>
      <button
        type="button"
        className="self-start p-1 rounded text-muted hover:text-text focus-visible:outline focus-visible:outline-2"
        aria-label={toggleLabel}
        title={toggleLabel}
        aria-expanded={!folded}
        aria-controls="relay-reconnect-details"
        onClick={() => setFolded(f => !f)}
      >
        {folded ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronUp size={14} aria-hidden="true" />}
      </button>
    </div>
  )
}
