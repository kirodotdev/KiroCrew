import { useEffect, useRef, useState } from 'react';

/** What the app's server got back when it asked the Kiro Crew for access (`GET /oauth/authorize`). */
export interface ConnectRequest {
  request_id: string;
  /** The code the owner sees on the Kiro Crew consent page. */
  user_code: string;
  /**
   * How many seconds the request had left when the app's server got it. When given, it
   * decides expiry instead of `expires_at`, so a browser clock that is off does not matter.
   */
  expires_in?: number;
  /** When the request lapses, in seconds since the epoch, judged on the browser's clock. */
  expires_at?: number;
  /** How long to wait between polls, in seconds. Default 2. */
  interval?: number;
}

/** Where a connect request stands, as the app's server learned it when it tried to get a token. */
export type ConnectAnswer = 'pending' | 'connected' | 'denied' | 'expired';

export interface ConnectButtonLabels {
  connect: string;
  connecting: string;
  code: string;
  waiting: string;
  connected: string;
  denied: string;
  expired: string;
  failed: string;
  retry: string;
}

export const CONNECT_BUTTON_LABELS: ConnectButtonLabels = {
  connect: 'Connect a Kiro Crew',
  connecting: 'Connecting…',
  code: 'Your code',
  waiting: 'Waiting for the owner of this Kiro Crew to answer',
  connected: 'Connected to Kiro Crew',
  denied: 'The owner of this Kiro Crew said no.',
  expired: 'The request ran out of time before the owner answered.',
  failed: 'Could not ask Kiro Crew for access. Try again.',
  retry: 'Try again',
};

export interface ConnectButtonProps {
  /** Asks the Kiro Crew for access. The app's own server calls `/oauth/*`; this component never does. */
  onConnect: () => Promise<ConnectRequest>;
  /** Asks the app's server whether the owner has answered. */
  onPoll: (requestId: string) => Promise<ConnectAnswer>;
  /** Called once when the owner agreed. */
  onConnected?: () => void;
  labels?: Partial<ConnectButtonLabels>;
}

type Phase =
  | { at: 'idle' | 'starting' | 'connected' | 'denied' | 'expired' | 'failed' }
  | { at: 'waiting'; request: ConnectRequest; deadline: Deadline | undefined };

// `expires_in` is timed on performance.now(), which a change of the system clock does not
// move; only the `expires_at` fallback uses the wall clock.
type Deadline = { on: 'monotonic' | 'wall'; at: number };

function deadlineOf(request: ConnectRequest): Deadline | undefined {
  if (request.expires_in !== undefined) return { on: 'monotonic', at: performance.now() + request.expires_in * 1000 };
  return request.expires_at !== undefined ? { on: 'wall', at: request.expires_at * 1000 } : undefined;
}

const nowOn = (deadline: Deadline) => (deadline.on === 'monotonic' ? performance.now() : Date.now());

const ANSWERS: ReadonlySet<string> = new Set(['connected', 'denied', 'expired']);

const DEFAULT_INTERVAL_S = 2;
// shortcut: how long a poll still in flight at expiry may take to answer; a proposed
// default, to revisit with measurements of the app servers' exchange time.
const EXPIRY_GRACE_MS = 10_000;

/**
 * A button that asks the Kiro Crew for access, shows the code the owner sees, and waits
 * for the owner's answer. It polls `onPoll` every `interval` seconds, one poll at a time,
 * and stops when the owner answers, when the request lapses (`expires_in` from its
 * arrival, else `expires_at`), or on unmount. A poll still
 * in flight at `expires_at` gets 10 seconds more to answer. A poll that throws is tried again at the next interval.
 */
export function ConnectButton({ onConnect, onPoll, onConnected, labels }: ConnectButtonProps) {
  const text = { ...CONNECT_BUTTON_LABELS, ...labels };
  const [phase, setPhase] = useState<Phase>({ at: 'idle' });
  const calls = useRef({ onPoll, onConnected });
  calls.current = { onPoll, onConnected };
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const request = phase.at === 'waiting' ? phase.request : undefined;
  const deadline = phase.at === 'waiting' ? phase.deadline : undefined;
  useEffect(() => {
    if (!request) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    let grace: ReturnType<typeof setTimeout> | undefined;
    let polling = false;
    const pastExpiry = () => deadline !== undefined && nowOn(deadline) >= deadline.at;
    const intervalMs = Math.max(0.5, request.interval ?? DEFAULT_INTERVAL_S) * 1000;
    const end = (at: 'connected' | 'denied' | 'expired') => {
      stopped = true;
      setPhase({ at });
      if (at === 'connected') calls.current.onConnected?.();
    };
    const tick = async () => {
      if (stopped) return;
      if (pastExpiry()) return end('expired');
      let answer: ConnectAnswer = 'pending';
      polling = true;
      try {
        answer = await calls.current.onPoll(request.request_id);
      } catch {
        // The app's server could not tell this time; ask again at the next interval.
      } finally {
        polling = false;
      }
      if (stopped) return;
      // An answer that arrives just after expiry still counts: the owner may have agreed
      // in time, and the app's server may hold the grant already.
      // An answer outside the four is read as pending, so it cannot leave a blank message.
      if (ANSWERS.has(answer)) return end(answer as 'connected' | 'denied' | 'expired');
      if (pastExpiry()) return end('expired');
      timer = setTimeout(() => void tick(), intervalMs);
    };
    timer = setTimeout(() => void tick(), intervalMs);
    // The code expires on its own clock. A poll still in flight then gets EXPIRY_GRACE_MS
    // to answer, so a hung poll cannot hold the button past expiry.
    if (deadline !== undefined) {
      const armExpiry = () => {
        // Clamp long waits and re-arm if the wall clock moved back before this fires.
        const left = Math.min(2 ** 31 - 1, Math.max(0, deadline.at - nowOn(deadline)));
        expiry = setTimeout(() => {
          if (stopped) return;
          if (!pastExpiry()) return armExpiry();
          if (!polling) return end('expired');
          if (timer !== undefined) clearTimeout(timer);
          grace = setTimeout(() => { if (!stopped) end('expired'); }, EXPIRY_GRACE_MS);
        }, left);
      };
      armExpiry();
    }
    return () => {
      stopped = true;
      if (timer !== undefined) clearTimeout(timer);
      if (expiry !== undefined) clearTimeout(expiry);
      if (grace !== undefined) clearTimeout(grace);
    };
  }, [request, deadline]);

  const start = () => {
    setPhase({ at: 'starting' });
    Promise.resolve().then(() => onConnect()).then(
      (req) => { if (mounted.current) setPhase({ at: 'waiting', request: req, deadline: deadlineOf(req) }); },
      () => { if (mounted.current) setPhase({ at: 'failed' }); },
    );
  };

  if (phase.at === 'idle' || phase.at === 'starting') {
    return (
      <div className="kcui-root kcui-connect kcui-connect--idle">
        <button type="button" className="kcui-button kcui-button--primary" onClick={start} disabled={phase.at === 'starting'}>
          {phase.at === 'starting' ? text.connecting : text.connect}
        </button>
      </div>
    );
  }
  if (phase.at === 'waiting') {
    return (
      <div className="kcui-root kcui-connect kcui-connect--waiting" role="status">
        <p className="kcui-connect__code">
          <span className="kcui-muted">{text.code}</span> <strong className="kcui-code">{phase.request.user_code}</strong>
        </p>
        <p className="kcui-muted kcui-connect__wait"><span className="kcui-dot kcui-dot--accent kcui-dot--pulse" aria-hidden="true" />{text.waiting}</p>
      </div>
    );
  }
  if (phase.at === 'connected') {
    return (
      <div className="kcui-root kcui-connect kcui-connect--connected" role="status">
        <p className="kcui-ok kcui-connect__answer"><span className="kcui-dot kcui-dot--ok" aria-hidden="true" />{text.connected}</p>
      </div>
    );
  }
  return (
    <div className={`kcui-root kcui-connect kcui-connect--${phase.at}`} role="alert">
      <p className="kcui-problem">{text[phase.at]}</p>
      <button type="button" className="kcui-button" onClick={start}>{text.retry}</button>
    </div>
  );
}
