import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ConnectButton, type ConnectAnswer } from '../src/index.js';

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] }));
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('ConnectButton', () => {
  it('shows the code, polls at the interval until the owner agrees, then says connected', async () => {
    const answers: ConnectAnswer[] = ['pending', 'connected'];
    const onPoll = vi.fn(async () => answers.shift() ?? 'pending');
    const onConnected = vi.fn();
    const onConnect = vi.fn(async () => ({ request_id: 'req_1', user_code: 'ABCD-EFGH', interval: 3 }));
    render(<ConnectButton onConnect={onConnect} onPoll={onPoll} onConnected={onConnected} />);

    fireEvent.click(screen.getByRole('button', { name: 'Connect a Kiro Crew' }));
    await advance(0);
    expect(screen.getByRole('status').textContent).toContain('ABCD-EFGH');
    expect(screen.getByRole('status').textContent).toContain('Waiting for the owner of this Kiro Crew to answer');

    await advance(2_999);
    expect(onPoll).not.toHaveBeenCalled();
    await advance(1);
    expect(onPoll).toHaveBeenCalledTimes(1);
    expect(onPoll).toHaveBeenCalledWith('req_1');
    expect(screen.getByRole('status').textContent).toContain('ABCD-EFGH');

    await advance(3_000);
    expect(onPoll).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status').textContent).toBe('Connected to Kiro Crew');
    expect(onConnected).toHaveBeenCalledTimes(1);

    await advance(30_000);
    expect(onPoll).toHaveBeenCalledTimes(2);
  });

  it('polls every 2 seconds by default and keeps polling after a poll that throws', async () => {
    const onPoll = vi.fn<(id: string) => Promise<ConnectAnswer>>()
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValue('pending');
    render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C' })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status').textContent).toContain('Waiting');
  });

  it('shows denied with a retry that asks again', async () => {
    const onConnect = vi.fn(async () => ({ request_id: 'r', user_code: 'C' }));
    render(<ConnectButton onConnect={onConnect} onPoll={async () => 'denied'} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(screen.getByRole('alert').textContent).toContain('The owner of this Kiro Crew said no.');
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await advance(0);
    expect(onConnect).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status').textContent).toContain('Waiting');
  });

  it('shows expired once expires_at passes, without asking the server again', async () => {
    const onPoll = vi.fn(async (): Promise<ConnectAnswer> => 'pending');
    const expiresAt = Math.floor(Date.now() / 1000) + 3;
    render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C', expires_at: expiresAt })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert').textContent).toContain('ran out of time');
  });

  it('shows a failed start with retry when onConnect throws synchronously', async () => {
    const onConnect = vi.fn(() => { throw new Error('no'); });
    const onPoll = vi.fn(async (): Promise<ConnectAnswer> => 'pending');
    render(<ConnectButton onConnect={onConnect} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button', { name: 'Connect a Kiro Crew' }));
    await advance(0);
    expect(screen.getByRole('alert').textContent).toContain('Could not ask Kiro Crew for access. Try again.');
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await advance(0);
    expect(onConnect).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('alert').textContent).toContain('Could not ask Kiro Crew for access. Try again.');
    expect(onPoll).not.toHaveBeenCalled();
  });

  it('shows a failed start and stops polling on unmount', async () => {
    const { unmount } = render(
      <ConnectButton onConnect={() => Promise.reject(new Error('no'))} onPoll={async () => 'pending'} />,
    );
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    expect(screen.getByRole('alert').textContent).toContain('Could not ask Kiro Crew for access. Try again.');
    unmount();

    const onPoll = vi.fn(async (): Promise<ConnectAnswer> => 'pending');
    const view = render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C' })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    view.unmount();
    await advance(10_000);
    expect(onPoll).not.toHaveBeenCalled();
  });

  it('takes its words from labels', async () => {
    render(
      <ConnectButton
        onConnect={async () => ({ request_id: 'r', user_code: 'C' })}
        onPoll={async () => 'pending'}
        labels={{ connect: 'Verbinden', waiting: 'Warten' }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Verbinden' }));
    await advance(0);
    expect(screen.getByRole('status').textContent).toContain('Warten');
  });
});

describe('ConnectButton, while a poll hangs', () => {
  it('still shows expired once expires_at passes', async () => {
    const onPoll = vi.fn((): Promise<ConnectAnswer> => new Promise(() => undefined));
    const expiresAt = Math.floor(Date.now() / 1000) + 5;
    render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C', expires_at: expiresAt })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    await advance(3_000);
    expect(screen.getByRole('status').textContent).toContain('Waiting');
    await advance(10_000);
    expect(screen.getByRole('alert').textContent).toContain('ran out of time');
  });

  it('keeps a connected answer that arrives just after expires_at', async () => {
    let answer: (a: ConnectAnswer) => void = () => undefined;
    const onPoll = vi.fn((): Promise<ConnectAnswer> => new Promise((resolve) => { answer = resolve; }));
    const onConnected = vi.fn();
    const expiresAt = Math.floor(Date.now() / 1000) + 3;
    render(
      <ConnectButton
        onConnect={async () => ({ request_id: 'r', user_code: 'C', expires_at: expiresAt })}
        onPoll={onPoll}
        onConnected={onConnected}
      />,
    );
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    await advance(2_000);
    await act(async () => answer('connected'));
    expect(screen.getByRole('status').textContent).toBe('Connected to Kiro Crew');
    expect(onConnected).toHaveBeenCalledTimes(1);
  });
});

describe('ConnectButton, with a browser clock that is off', () => {
  it('re-arms wall-clock expiry after the clock moves backward while a poll hangs', async () => {
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'));
    const onPoll = vi.fn((): Promise<ConnectAnswer> => new Promise(() => undefined));
    const expiresAt = Date.now() / 1000 + 5;
    render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C', expires_at: expiresAt })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    vi.setSystemTime(Date.now() - 10_000);
    await advance(3_000); // The original timer fires ten seconds before the wall-clock deadline.
    expect(screen.getByRole('status').textContent).toContain('Waiting');
    await advance(10_000); // The real deadline starts the grace period.
    expect(screen.getByRole('status').textContent).toContain('Waiting');
    await advance(9_999);
    expect(screen.queryByRole('alert')).toBeNull();
    await advance(1);
    expect(screen.getByRole('alert').textContent).toContain('ran out of time');
    expect(onPoll).toHaveBeenCalledTimes(1);
  });

  it('counts expires_in from when the request arrived, not expires_at', async () => {
    const onPoll = vi.fn(async (): Promise<ConnectAnswer> => 'pending');
    // The gateway's clock is ten minutes behind this browser's.
    const expiresAt = Math.floor(Date.now() / 1000) - 1;
    render(
      <ConnectButton
        onConnect={async () => ({ request_id: 'r', user_code: 'C', expires_at: expiresAt, expires_in: 600 })}
        onPoll={onPoll}
      />,
    );
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('status').textContent).toContain('Waiting');
    await advance(600_000);
    expect(screen.getByRole('alert').textContent).toContain('ran out of time');
  });

  it('does not end an expires_in request early when the system clock jumps ahead', async () => {
    const onPoll = vi.fn(async (): Promise<ConnectAnswer> => 'pending');
    render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C', expires_in: 600 })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    vi.setSystemTime(Date.now() + 3_600_000);
    await advance(2_000);
    expect(onPoll).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('status').textContent).toContain('Waiting');
  });

  it('reads an answer outside the four as pending', async () => {
    const onPoll = vi.fn(async () => 'error' as ConnectAnswer);
    render(<ConnectButton onConnect={async () => ({ request_id: 'r', user_code: 'C' })} onPoll={onPoll} />);
    fireEvent.click(screen.getByRole('button'));
    await advance(0);
    await advance(4_000);
    expect(onPoll).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status').textContent).toContain('Waiting');
  });
});
