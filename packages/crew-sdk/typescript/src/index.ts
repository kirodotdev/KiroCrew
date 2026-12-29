/**
 * The TypeScript client for the Crew API of a Kiro Crew. PREVIEW.
 *
 *   import { createCrew, listModels, unwrap } from '@aws/kiro-crew';
 *
 *   const crew = createCrew({ baseUrl: 'http://127.0.0.1:5476', token });
 *   const models = unwrap(await listModels({ client: crew.client }));
 *
 * Everything under ./generated comes from the Crew API spec and is never edited
 * by hand: one function per operation, and the types. This file is the
 * hand-written part: the address, the credential, the declared API version,
 * typed errors, and streaming.
 */
import { type Client, createClient, createConfig } from './generated/client/index.js';
import type {
  CreateResponseRequest,
  Error as CrewErrorBody,
  Event as CrewEvent,
  ResponseStreamEvent,
} from './generated/types.gen.js';

export * from './generated/index.js';

/** The Crew API version this client was generated from. Sent as Crew-API-Version. */
export const CREW_API_VERSION = '1.0';
export const DEFAULT_BASE_URL = 'http://127.0.0.1:5476';

/** A Bearer credential, or a function that returns the current one. */
export type Token = string | (() => string | Promise<string>);

export interface CrewOptions {
  /** Where the Kiro Crew is. Default: the gateway on this machine. */
  baseUrl?: string;
  /**
   * The Bearer credential. Local access tokens last 5 minutes, so an app that
   * refreshes passes a function. It is never logged or put in an error message.
   */
  token?: Token;
  /** The Crew API version to declare; null sends no header. */
  apiVersion?: string | null;
  fetch?: typeof fetch;
}

/** A refusal: the status, and the error body the spec documents when it parses. */
export class CrewApiError extends Error {
  readonly status: number;
  /** The Crew API error code, the OAuth error name, or the sibling `code` beside a text `error`. The set is open: fall back on status. */
  readonly code: string | undefined;
  readonly type: string | undefined;
  readonly requestId: string | undefined;
  /** Seconds, from Retry-After. */
  readonly retryAfter: number | undefined;
  readonly body: CrewErrorBody | unknown;
  readonly response: Response;

  constructor(response: Response, body: unknown) {
    const inner = (body as { error?: unknown } | undefined)?.error;
    let code: string | undefined;
    let type: string | undefined;
    let message: string | undefined;
    let requestId: string | undefined;
    if (inner && typeof inner === 'object') {
      ({ code, type, message, request_id: requestId } = inner as Record<string, string | undefined>);
    } else if (typeof inner === 'string') {
      const sibling = (body as { code?: unknown } | undefined)?.code;
      if (typeof sibling === 'string' && sibling !== inner) {
        // A gateway refusal outside the contract: a message, and its code beside it.
        code = sibling;
        message = inner;
      } else {
        // The OAuth error body (the local authorization routes repeat `error` as `code`).
        code = inner;
        type = 'oauth_error';
        const description = (body as { error_description?: unknown } | undefined)?.error_description;
        message = typeof description === 'string' ? description : undefined;
      }
    }
    super(`${response.status}${code ? ` ${code}` : ''}${message ? `: ${message}` : ''}`);
    this.name = 'CrewApiError';
    this.status = response.status;
    this.code = code;
    this.type = type;
    this.requestId = requestId ?? response.headers.get('x-request-id') ?? undefined;
    const retry = Number(response.headers.get('retry-after'));
    this.retryAfter = Number.isFinite(retry) && response.headers.has('retry-after') ? retry : undefined;
    this.body = body;
    this.response = response;
  }
}

/**
 * A chat stream that closed before its turn's terminal event (response.completed,
 * response.failed or response.incomplete): the reply it carried is cut off. The
 * server closes a stream that way when the chat leaves the list or the credential
 * fails its check. Resume with `responseId` and `startingAfter: sequenceNumber`.
 */
export class StreamClosedError extends Error {
  /** The Response id of this run, when the stream named it or the caller passed it. */
  readonly responseId: string | undefined;
  /** The sequence_number of the last event read, when any was. */
  readonly sequenceNumber: number | undefined;

  constructor(responseId: string | undefined, sequenceNumber: number | undefined) {
    super(
      'the chat stream closed before the turn ended' +
        (responseId ? ` (response ${responseId}, after event ${sequenceNumber ?? 'none'})` : ''),
    );
    this.name = 'StreamClosedError';
    this.responseId = responseId;
    this.sequenceNumber = sequenceNumber;
  }
}

const TERMINAL_EVENTS = new Set(['response.completed', 'response.failed', 'response.incomplete']);

/**
 * The data of a generated call, or a thrown CrewApiError.
 *
 * Generated functions return `{ data, error, response }` and never throw on a
 * refusal. `unwrap(await listModels(...))` gives the data or throws.
 */
export function unwrap<T>(result: { data?: T; error?: unknown; response?: Response }): T {
  if (result.response === undefined) throw result.error; // the request never got an answer
  if (result.error !== undefined || !result.response.ok) {
    throw new CrewApiError(result.response, result.error);
  }
  return result.data as T;
}

export interface StreamOptions {
  signal?: AbortSignal;
  idempotencyKey?: string;
}

export interface Crew {
  /** Pass this as `client` to every generated function. */
  readonly client: Client;
  readonly baseUrl: string;
  /**
   * Options for the stock `openai` client: only the address and the key differ.
   * `new OpenAI(await crew.openaiOptions())`. The key is read once, here.
   */
  openaiOptions(): Promise<{ baseURL: string; apiKey: string }>;
  /** POST /v1/responses with `stream: true`; yields each event as it arrives. */
  streamResponse(body: CreateResponseRequest, options?: StreamOptions): AsyncGenerator<ResponseStreamEvent>;
  /**
   * GET /v1/responses/{id}?stream=true: pick a stream up after event `startingAfter`.
   * A stream that starts with `response.created` (or at a `sequence_number` not past
   * `startingAfter`) is the whole stream again, as the server sends for a cursor taken
   * after a tool call: drop the text gathered so far and rebuild it from this one.
   */
  resumeResponse(responseId: string, options?: StreamOptions & { startingAfter?: number }): AsyncGenerator<ResponseStreamEvent>;
  /**
   * GET /v1/crew/events as an event stream: one conversation's or one dashboard chat's
   * events when named, else the instance's. Pass the last `seq` you handled as `since` to
   * resume. Naming both `conversation` and `chat` throws a TypeError and sends nothing.
   */
  streamEvents(
    options?: StreamOptions & { conversation?: string; chat?: string; bot?: string[]; since?: number },
  ): AsyncGenerator<CrewEvent>;
  /** Follow a chat's running turn (owner only); resume with responseId and startingAfter. */
  streamChat(chatId: string, options?: StreamOptions & { responseId?: string; startingAfter?: number }): AsyncGenerator<ResponseStreamEvent>;
}

export function createCrew(options: CrewOptions = {}): Crew {
  let baseUrl = options.baseUrl ?? DEFAULT_BASE_URL;
  // A loop, not /\/+$/: that pattern backtracks on a long run of '/' that is not at the end.
  while (baseUrl.endsWith('/')) baseUrl = baseUrl.slice(0, -1);
  const apiVersion = options.apiVersion === undefined ? CREW_API_VERSION : options.apiVersion;
  const doFetch = options.fetch ?? globalThis.fetch;
  const bearer = async (): Promise<string | undefined> =>
    typeof options.token === 'function' ? options.token() : options.token;

  const client = createClient(
    createConfig({
      baseUrl,
      fetch: doFetch,
      // Only operations that list a security scheme in the spec get the credential.
      auth: bearer,
      headers: apiVersion ? { 'Crew-API-Version': apiVersion } : {},
      // A redirect is handed back, never followed, so the credential goes nowhere else.
      redirect: 'manual',
    }),
  );

  // One attempt, never a retry: sending POST /v1/responses again would run, and
  // charge for, a second turn. The generated SSE helper retries by default, so
  // streaming does not go through it.
  async function* sse<T>(
    method: 'GET' | 'POST',
    path: string,
    query: Record<string, string | number | boolean | string[] | undefined>,
    body: unknown,
    stream: StreamOptions | undefined,
  ): AsyncGenerator<T> {
    const url = new URL(baseUrl + path);
    for (const [name, value] of Object.entries(query)) {
      for (const one of Array.isArray(value) ? value : [value]) {
        if (one !== undefined) url.searchParams.append(name, String(one));
      }
    }
    const headers = new Headers({ Accept: 'text/event-stream' });
    const token = await bearer();
    if (token) headers.set('Authorization', `Bearer ${token}`);
    if (apiVersion) headers.set('Crew-API-Version', apiVersion);
    if (stream?.idempotencyKey) headers.set('Idempotency-Key', stream.idempotencyKey);
    if (body !== undefined) headers.set('Content-Type', 'application/json');

    const response = await doFetch(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: stream?.signal,
      redirect: 'manual',
    });
    if (!response.ok || !response.body) {
      throw new CrewApiError(response, await response.json().catch(() => undefined));
    }

    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '';
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) return;
        buffer = (buffer + value).replace(/\r\n?/g, '\n');
        const blocks = buffer.split('\n\n');
        buffer = blocks.pop() ?? '';
        for (const block of blocks) {
          const lines = block.split('\n');
          const data = lines
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).replace(/^ /, ''))
            .join('\n');
          if (data === '' || data === '[DONE]') continue; // a keep-alive comment, or the OpenAI end mark
          const parsed = JSON.parse(data) as unknown;
          // /v1/crew/events ends a stream it cannot continue with an `event: error`
          // frame whose data is the error envelope (410 resync_required). That is a
          // refusal, not an event. A Responses stream's `error` event has no
          // envelope (`{"type": "error", ...}`) and is yielded like any other event.
          const envelope = (parsed as { error?: unknown } | null)?.error;
          if ((lines.includes('event: error') || lines.includes('event:error')) && envelope && typeof envelope === 'object') {
            throw new CrewApiError(new Response(null, { status: 410, headers: response.headers }), parsed);
          }
          yield parsed as T;
        }
      }
    } finally {
      await reader.cancel().catch(() => undefined);
    }
  }

  return {
    client,
    baseUrl,
    openaiOptions: async () => ({ baseURL: `${baseUrl}/v1`, apiKey: (await bearer()) ?? '' }),
    streamResponse: (body, stream) => sse('POST', '/v1/responses', {}, { ...body, stream: true }, stream),
    resumeResponse: (responseId, stream) =>
      sse(
        'GET',
        `/v1/responses/${encodeURIComponent(responseId)}`,
        { stream: true, starting_after: stream?.startingAfter },
        undefined,
        stream,
      ),
    streamChat: async function* (chatId, stream) {
      let responseId = stream?.responseId;
      let sequenceNumber = stream?.startingAfter;
      let ended = false;
      for await (const event of sse<ResponseStreamEvent>(
        'GET',
        `/v1/crew/chats/${encodeURIComponent(chatId)}/stream`,
        { response_id: stream?.responseId, starting_after: stream?.startingAfter },
        undefined,
        stream,
      )) {
        responseId = event.response?.id ?? responseId;
        sequenceNumber = event.sequence_number ?? sequenceNumber;
        ended ||= TERMINAL_EVENTS.has(event.type);
        yield event;
        if (ended) return;
      }
      if (!ended) throw new StreamClosedError(responseId, sequenceNumber);
    },
    streamEvents: (stream) => {
      if (stream?.conversation !== undefined && stream.chat !== undefined) {
        throw new TypeError('conversation and chat cannot be combined');
      }
      return sse(
        'GET',
        '/v1/crew/events',
        { conversation: stream?.conversation, chat: stream?.chat, bot: stream?.bot, since: stream?.since },
        undefined,
        stream,
      );
    },
  };
}
