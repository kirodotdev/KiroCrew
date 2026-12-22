import { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { BotPicker } from '../src/index.js';
import { gateway, json, refusal } from './fake.js';

afterEach(cleanup);

const bot = (id: string, name: string, status = 'idle') => ({ object: 'bot', id, name, status });
const list = (data: unknown[]) => ({ object: 'list', data, has_more: false });

/** The text a person reads: the element's text without the aria-hidden letter avatar. */
const shown = (element: Element | null | undefined) => {
  if (!element) return undefined;
  const copy = element.cloneNode(true) as Element;
  copy.querySelectorAll('[aria-hidden="true"]').forEach((node) => node.remove());
  return copy.textContent;
};

function Controlled({ onChange }: { onChange: (id: string) => void }) {
  const [value, setValue] = useState<string | undefined>(undefined);
  return <BotPicker value={value} onChange={(id) => { setValue(id); onChange(id); }} />;
}

describe('BotPicker', () => {
  it('lists the grant’s Bots with their status', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/bots': () => json(200, list([bot('bot_front', 'Front agent'), bot('bot_coder', 'Coder', 'busy')])),
    });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    expect(screen.getByRole('status').textContent).toBe('Loading Bots…');
    const options = await screen.findAllByRole('option');
    expect(options.map(shown)).toEqual(['Front agentidle', 'Coderbusy']);
    expect(screen.getByRole('listbox', { name: 'Bots' })).toBeTruthy();
  });

  it('moves with the arrow keys and chooses with Enter', async () => {
    const onChange = vi.fn();
    const { wrapper } = gateway({
      'GET /v1/crew/bots': () => json(200, list([bot('a', 'A'), bot('b', 'B'), bot('c', 'C')])),
    });
    render(<Controlled onChange={onChange} />, { wrapper });
    const box = await screen.findByRole('listbox');
    expect(box.getAttribute('tabindex')).toBe('0');
    fireEvent.keyDown(box, { key: 'ArrowDown' });
    fireEvent.keyDown(box, { key: 'ArrowDown' });
    fireEvent.keyDown(box, { key: 'ArrowDown' });
    expect(shown(document.getElementById(box.getAttribute('aria-activedescendant')!))).toBe('Cidle');
    fireEvent.keyDown(box, { key: 'ArrowUp' });
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(onChange).toHaveBeenLastCalledWith('b');
    expect(shown(screen.getByRole('option', { selected: true }))).toBe('Bidle');
    fireEvent.keyDown(box, { key: 'Home' });
    fireEvent.keyDown(box, { key: ' ' });
    expect(onChange).toHaveBeenLastCalledWith('a');
  });

  it('shows each Bot\'s initial as an avatar that is not part of the option\'s name', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/bots': () => json(200, list([bot('bot_front', 'Front agent'), bot('bot_coder', 'Coder', 'busy')])),
    });
    render(<BotPicker value="bot_coder" onChange={() => undefined} />, { wrapper });
    const coder = await screen.findByRole('option', { name: 'Coder busy' });
    expect(screen.getByRole('option', { name: 'Front agent idle' })).toBeTruthy();
    const avatar = coder.querySelector('.kcui-avatar');
    expect(avatar?.textContent).toBe('C');
    expect(avatar?.getAttribute('aria-hidden')).toBe('true');
    expect(coder.hasAttribute('data-initial')).toBe(false);
  });

  it('chooses a Bot on click', async () => {
    const onChange = vi.fn();
    const { wrapper } = gateway({ 'GET /v1/crew/bots': () => json(200, list([bot('a', 'A'), bot('b', 'B')])) });
    render(<BotPicker value="a" onChange={onChange} />, { wrapper });
    fireEvent.click(await screen.findByText('B', { selector: '.kcui-picker__name' }));
    expect(onChange).toHaveBeenCalledWith('b');
  });

  it('says so when the grant may use no Bot', async () => {
    const { wrapper } = gateway({ 'GET /v1/crew/bots': () => json(200, list([])) });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('may use no Bot yet'));
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('shows a failed read with a retry that reads again', async () => {
    let fail = true;
    const { wrapper } = gateway({
      'GET /v1/crew/bots': () => (fail ? refusal(403, 'insufficient_scope') : json(200, list([bot('a', 'A')]))),
    });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Could not load the Bots.'));
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('option')).toBeTruthy();
  });

  it('takes its words from labels', async () => {
    const { wrapper } = gateway({ 'GET /v1/crew/bots': () => json(200, list([bot('a', 'A', 'busy')])) });
    render(<BotPicker onChange={() => undefined} labels={{ list: 'Agents', status: { busy: 'working' } }} />, { wrapper });
    const box = await screen.findByRole('listbox', { name: 'Agents' });
    expect(box.textContent).toContain('working');
  });
});

describe('BotPicker, over time', () => {
  afterEach(() => vi.useRealTimers());

  it('lets a 20-second first read finish without starting another read', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let finish: (() => void) | undefined;
    const signals: AbortSignal[] = [];
    const { wrapper } = gateway({
      'GET /v1/crew/bots': (request) => new Promise<Response>((resolve, reject) => {
        signals.push(request.signal);
        finish = () => resolve(json(200, list([bot('bot_coder', 'Coder')])));
        request.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
      }),
    });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    await act(async () => undefined);
    expect(signals).toHaveLength(1);
    await act(async () => { vi.advanceTimersByTime(15_000); });
    expect(signals).toHaveLength(1);
    expect(signals[0]!.aborted).toBe(false);
    await act(async () => { vi.advanceTimersByTime(5_000); finish!(); });
    expect(shown(await screen.findByRole('option'))).toBe('Coderidle');
    expect(signals).toHaveLength(1);
  });

  it('reads the Bots again every 15 seconds, so a status stays current', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let status = 'idle';
    const { wrapper } = gateway({ 'GET /v1/crew/bots': () => json(200, list([bot('bot_coder', 'Coder', status)])) });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    await waitFor(() => expect(shown(screen.getByRole('option'))).toBe('Coderidle'));
    status = 'busy';
    await act(async () => { vi.advanceTimersByTime(15_000); });
    await waitFor(() => expect(shown(screen.getByRole('option'))).toBe('Coderbusy'));
  });

  it('scrolls the last option into view on End inside a shadow root', async () => {
    const host = document.createElement('div');
    document.body.append(host);
    const root = host.attachShadow({ mode: 'open' });
    const mount = document.createElement('div');
    root.append(mount);
    const scrolled: Element[] = [];
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) { scrolled.push(this); };
    try {
      const { wrapper } = gateway({
        'GET /v1/crew/bots': () => json(200, list([bot('a', 'Alpha'), bot('b', 'Beta'), bot('c', 'Gamma')])),
      });
      render(<BotPicker onChange={() => undefined} />, { wrapper, container: mount });
      const box = await within(mount).findByRole('listbox');
      const last = within(box).getAllByRole('option').at(-1)!;
      fireEvent.keyDown(box, { key: 'End' });
      expect(box.getAttribute('aria-activedescendant')).toBe(last.id);
      await waitFor(() => expect(scrolled.at(-1)).toBe(last));
    } finally {
      Element.prototype.scrollIntoView = original;
      cleanup();
      host.remove();
    }
  });

  it('scrolls the option the keyboard moves to into view', async () => {
    const scrolled: string[] = [];
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) { scrolled.push(shown(this) ?? ''); };
    try {
      const { wrapper } = gateway({
        'GET /v1/crew/bots': () => json(200, list([bot('a', 'Alpha'), bot('b', 'Beta'), bot('c', 'Gamma')])),
      });
      render(<BotPicker onChange={() => undefined} />, { wrapper });
      fireEvent.keyDown(await screen.findByRole('listbox'), { key: 'End' });
      await waitFor(() => expect(scrolled.at(-1)).toBe('Gammaidle'));
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });
});

describe('BotPicker, after a revoke', () => {
  afterEach(() => vi.useRealTimers());

  it.each([
    [401, 'token_revoked'],
    [403, 'grant_paused'],
    [401, 'invalid_token'],
  ])('keeps cached Bots hidden after %s %s until a read succeeds', async (status, code) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let result = 'success';
    const { wrapper, seen } = gateway({
      'GET /v1/crew/bots': () => {
        if (result === 'refused') return refusal(status, code);
        if (result === 'unreachable') throw new TypeError('no answer');
        return json(200, list([bot('bot_coder', 'Coder')]));
      },
    });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    await screen.findByRole('option');
    result = 'refused';
    await act(async () => { vi.advanceTimersByTime(15_000); });
    expect(screen.queryByRole('option')).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('Could not load the Bots.');
    result = 'unreachable';
    await act(async () => { vi.advanceTimersByTime(15_000); });
    expect(seen).toHaveLength(3);
    expect(screen.queryByRole('option')).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('Could not load the Bots.');
    result = 'success';
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(shown(await screen.findByRole('option'))).toBe('Coderidle');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('stops offering the Bots once a re-read says the access was revoked', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let revoked = false;
    const { wrapper } = gateway({
      'GET /v1/crew/bots': () => (revoked ? refusal(401, 'token_revoked') : json(200, list([bot('bot_coder', 'Coder')]))),
    });
    render(<BotPicker onChange={() => undefined} />, { wrapper });
    await screen.findByRole('option');
    revoked = true;
    await act(async () => { vi.advanceTimersByTime(15_000); });
    await waitFor(() => expect(screen.queryByRole('option')).toBeNull());
    expect(screen.getByRole('alert').textContent).toContain('Could not load the Bots.');
  });
});
