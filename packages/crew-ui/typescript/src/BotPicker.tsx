import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import type { Bot } from '@aws/kiro-crew';

import { connectionProblem } from './connection.js';
import { initialOf } from './initial.js';
import { useBots } from './reads.js';

export interface BotPickerLabels {
  list: string;
  loading: string;
  empty: string;
  failed: string;
  retry: string;
  status: Record<Bot['status'], string>;
}

export const BOT_PICKER_LABELS: BotPickerLabels = {
  list: 'Bots',
  loading: 'Loading Bots…',
  empty: 'This app may use no Bot yet. The owner of this Kiro Crew chooses which Bots it may use.',
  failed: 'Could not load the Bots.',
  retry: 'Try again',
  status: { idle: 'idle', busy: 'busy' },
};

// shortcut: a fixed re-read so a Bot's idle or busy status stays current; a proposed
// default, to replace with the grant's bot events once the kit follows them.
const BOT_STATUS_REFRESH_MS = 15_000;

export interface BotPickerProps {
  /** The id of the chosen Bot. */
  value?: string;
  onChange: (botId: string) => void;
  labels?: Partial<Omit<BotPickerLabels, 'status'>> & { status?: Partial<BotPickerLabels['status']> };
}

/**
 * The Bots the app's grant may use, with their status, as a listbox. Arrow keys, Home and
 * End move through it; Enter or Space chooses the Bot; a click chooses it too. The list is
 * read again every 15 seconds while the page is visible, so each status stays current.
 */
export function BotPicker({ value, onChange, labels }: BotPickerProps) {
  const text = { ...BOT_PICKER_LABELS, ...labels, status: { ...BOT_PICKER_LABELS.status, ...labels?.status } };
  const bots = useBots();
  const id = useId();
  const [active, setActive] = useState<string | undefined>(undefined);
  const activeOption = useRef<HTMLLIElement>(null);
  const { refresh } = bots;
  // Read at each tick, so a read still in flight is never aborted by the next refresh.
  const loading = useRef(bots.loading);
  loading.current = bots.loading;
  useEffect(() => {
    const every = setInterval(() => {
      if (!loading.current && (typeof document === 'undefined' || document.visibilityState === 'visible')) refresh();
    }, BOT_STATUS_REFRESH_MS);
    return () => clearInterval(every);
  }, [refresh]);
  // Keep the option that the keyboard moved to on screen.
  useEffect(() => {
    if (active) activeOption.current?.scrollIntoView?.({ block: 'nearest' });
  }, [active]);

  // A grant that was revoked, paused or signed out cannot use the Bots it listed before.
  const problem = connectionProblem(bots.error);
  const refused = useRef(false);
  if (problem && problem !== 'unreachable') refused.current = true;
  else if (!bots.error && bots.data) refused.current = false;
  if (refused.current || (bots.error && !bots.data)) {
    return (
      <div className="kcui-root kcui-picker kcui-picker--note kcui-picker--failed" role="alert">
        <p className="kcui-problem">{text.failed}</p>
        <button type="button" className="kcui-button" onClick={bots.refresh}>{text.retry}</button>
      </div>
    );
  }
  if (!bots.data) {
    return <div className="kcui-root kcui-picker kcui-picker--note kcui-picker--loading" role="status"><p className="kcui-muted">{text.loading}</p></div>;
  }
  const list = bots.data;
  if (list.length === 0) {
    return <div className="kcui-root kcui-picker kcui-picker--note kcui-picker--empty" role="status"><p className="kcui-muted">{text.empty}</p></div>;
  }

  const current = list.find((b) => b.id === active) ?? list.find((b) => b.id === value) ?? list[0]!;
  const optionId = (botId: string) => `${id}-${botId}`;
  const onKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    const at = list.indexOf(current);
    const move = (to: number) => {
      event.preventDefault();
      setActive(list[Math.max(0, Math.min(list.length - 1, to))]!.id);
    };
    switch (event.key) {
      case 'ArrowDown': return move(at + 1);
      case 'ArrowUp': return move(at - 1);
      case 'Home': return move(0);
      case 'End': return move(list.length - 1);
      case 'Enter':
      case ' ':
        event.preventDefault();
        onChange(current.id);
        return;
    }
  };

  return (
    <div className="kcui-root kcui-picker">
      <ul
        className="kcui-picker__list"
        role="listbox"
        tabIndex={0}
        aria-label={text.list}
        aria-activedescendant={optionId(current.id)}
        onKeyDown={onKeyDown}
      >
        {list.map((bot) => (
          <li
            key={bot.id}
            ref={bot.id === current.id ? activeOption : undefined}
            id={optionId(bot.id)}
            role="option"
            aria-selected={bot.id === value}
            className={`kcui-picker__option${bot.id === current.id ? ' kcui-picker__option--active' : ''}`}
            onClick={() => { setActive(bot.id); onChange(bot.id); }}
          >
            <span className="kcui-avatar" aria-hidden="true">{initialOf(bot.name)}</span>
            <span className="kcui-picker__name">{bot.name}</span>
            <span className={`kcui-badge kcui-badge--${bot.status}`}>{text.status[bot.status]}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
