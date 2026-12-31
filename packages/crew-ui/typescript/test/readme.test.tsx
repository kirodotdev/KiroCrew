// Renders the README's quickstart as written, so the example a reader copies works.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as client from '@aws/kiro-crew';
import { act, render } from '@testing-library/react';
import * as react from 'react';
import * as jsx from 'react/jsx-runtime';
import ts from 'typescript';
import { expect, it } from 'vitest';

import * as kit from '../src/index.js';
import { gateway, json, message, response } from './fake.js';

/** The quickstart's `App`, with `createCrew` answering from `crew` instead of the network. */
function quickstart(crew: client.Crew): react.ComponentType {
  const readme = readFileSync(join(import.meta.dirname, '..', 'README.md'), 'utf8');
  const source = /```tsx\r?\n([\s\S]*?)```/.exec(readme)![1]!;
  const { outputText } = ts.transpileModule(`${source}\nexport { App };`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  });
  const modules: Record<string, object> = {
    react, 'react/jsx-runtime': jsx, '@aws/kiro-crew': { ...client, createCrew: () => crew }, '@aws/kiro-crew-ui': kit,
  };
  const exports: { App?: react.ComponentType } = {};
  new Function('require', 'exports', outputText)((name: string) => modules[name], exports);
  return exports.App!;
}

it('keeps Ask disabled until the turn and its stop have both ended', async () => {
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  let answerCancel!: () => void;
  const emit = (event: object) => stream.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
  const done = response('resp_1', 'completed', [message('msg_1', 'Hello there')]);
  const { crew, seen } = gateway({
    'GET /v1/crew/bots': () => json(200, { object: 'list', data: [{ id: 'coder', name: 'Coder' }], has_more: false }),
    'POST /v1/responses': () => new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        stream = controller;
        emit({ type: 'response.created', sequence_number: 0, response: response('resp_1', 'in_progress') });
      },
    }), { headers: { 'content-type': 'text/event-stream' } }),
    'POST /v1/responses/resp_1/cancel': () => new Promise<Response>((resolve) => { answerCancel = () => resolve(json(200, done)); }),
  });
  const App = quickstart(crew);
  const { findByText, getByRole, unmount } = render(<App />);
  const ask = () => getByRole('button', { name: 'Ask' }) as HTMLButtonElement;
  try {
    await act(async () => {});
    await expect.poll(() => ask().disabled).toBe(false);
    act(() => ask().click());
    expect(ask().disabled).toBe(true);
    await findByText('running');
    act(() => getByRole('button', { name: 'Stop' }).click());
    await expect.poll(() => seen.some((request) => request.url.pathname.endsWith('/cancel'))).toBe(true);
    // The stream ends the turn first; the stop still waits for its answer.
    act(() => emit({ type: 'response.completed', sequence_number: 1, response: done }));
    await findByText('Hello there');
    await findByText('completed');
    expect(ask().disabled).toBe(true);
    await act(async () => answerCancel());
    await expect.poll(() => ask().disabled).toBe(false);
    expect(seen.filter((request) => request.url.pathname === '/v1/responses')).toHaveLength(1);
  } finally { unmount(); }
});
