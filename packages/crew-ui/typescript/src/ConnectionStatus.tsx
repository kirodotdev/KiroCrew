import { useEffect } from 'react';
import type { GrantSelf } from '@aws/kiro-crew';

import { useGrant } from './reads.js';

type PausedBy = NonNullable<NonNullable<GrantSelf['pause']>['by']>;

export interface ConnectionStatusLabels {
  checking: string;
  connected: string;
  paused: string;
  /** Why the grant is paused, by who or what paused it. */
  pausedBy: Record<PausedBy, string>;
  revoked: string;
  signedOut: string;
  unreachable: string;
  failed: string;
  reconnect: string;
}

export const CONNECTION_STATUS_LABELS: ConnectionStatusLabels = {
  checking: 'Checking the connection to Kiro Crew…',
  connected: 'Connected to Kiro Crew',
  paused: 'This app is paused until the owner resumes it in Kiro Crew.',
  pausedBy: {
    user: 'The owner paused this app.',
    monitor: 'Kiro Crew paused this app because it went past a usage limit.',
    reconsent: 'This app asks for more access. The owner must agree again in Kiro Crew.',
    entitlement: 'An extra permission of this app is waiting for the owner.',
    app_off: 'The owner turned this app off in Kiro Crew.',
  },
  revoked: 'The owner revoked this app’s access to Kiro Crew.',
  signedOut: 'This app is signed out of Kiro Crew.',
  unreachable: 'Kiro Crew is not reachable right now.',
  failed: 'Could not read the connection to Kiro Crew.',
  reconnect: 'Connect again',
};

export interface ConnectionStatusProps {
  /** Shown as a button when the access was revoked or the app is signed out. */
  onReconnect?: () => void;
  labels?: Partial<Omit<ConnectionStatusLabels, 'pausedBy'>> & { pausedBy?: Partial<Record<PausedBy, string>> };
}

/**
 * Whether the app can use the Kiro Crew now and, when it cannot, why (`GET /v1/crew/grant`).
 * It reads the grant again each time the page comes back into view, so a pause or a revoke
 * that happened meanwhile shows.
 */
export function ConnectionStatus({ onReconnect, labels }: ConnectionStatusProps) {
  const text = { ...CONNECTION_STATUS_LABELS, ...labels, pausedBy: { ...CONNECTION_STATUS_LABELS.pausedBy, ...labels?.pausedBy } };
  const grant = useGrant();
  const { refresh } = grant;
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => {
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onVisible);
    };
  }, [refresh]);

  let state: 'checking' | 'connected' | 'paused' | 'revoked' | 'signed_out' | 'unreachable' | 'failed';
  if (grant.problem) state = grant.problem;
  else if (grant.error) state = 'failed';
  else if (grant.data) state = 'connected';
  else state = 'checking';

  const by = grant.data?.pause?.by;
  const message = {
    checking: text.checking,
    connected: text.connected,
    paused: by ? text.pausedBy[by] ?? text.paused : text.paused,
    revoked: text.revoked,
    signed_out: text.signedOut,
    unreachable: text.unreachable,
    failed: text.failed,
  }[state];
  const tone = state === 'connected' ? 'ok' : state === 'checking' ? 'muted' : state === 'paused' ? 'warn' : 'problem';

  return (
    <div className={`kcui-root kcui-status kcui-status--${state}`} role="status" data-state={state}>
      <span className="kcui-status__pill">
        <span className={`kcui-dot kcui-dot--${tone}`} aria-hidden="true" />
        <span className="kcui-status__text">{message}</span>
      </span>
      {onReconnect && (state === 'revoked' || state === 'signed_out') && (
        <button type="button" className="kcui-button" onClick={onReconnect}>{text.reconnect}</button>
      )}
    </div>
  );
}
