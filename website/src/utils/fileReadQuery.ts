/**
 * The ONE `/api/file-read` fetch for a side-panel tab, and the cache key it
 * lives under.
 *
 * Three callers read a file into a tab: `usePanelDocumentActions.openFile`
 * (chip / tree click), `ChatPage`'s cold-tab hydration (after a reload), and
 * `MarkdownPanel`'s own disk refresh (Refresh, Cancel, the file watch). The
 * first two share the `['file-read', path]` React Query entry, so they must
 * store one shape; and all three must carry the backend's binary verdict with
 * the text, because the verdict decides whether the panel offers an editor at
 * all. It is read from the `X-File-Binary` header, not from the body: a `.json`
 * TEXT file is served as `application/json` too, so the content type cannot
 * tell the two apart. The same goes for the PARTIAL verdicts -- the body was
 * cut at the gateway's cap (`X-Truncated`), had credentials redacted
 * (`X-Redacted`) or was decoded with replacement (`X-Lossy-Decode`): a body
 * cannot tell any of them about itself (a whole file may quote the redaction
 * tag verbatim), so they ride in headers, and the panel
 * that keeps the last copy of a deleted file names a partial one as partial,
 * and why.
 */
import { i18nT } from '../i18n/t'
import { sendWhileSessionLoads } from '../api/sessionLoading'
import { fileReadUrl } from './fileReadUrl'

/** What a `['file-read', path]` cache entry holds. */
export interface FileReadResult {
  /** The file's text. `''` when the read failed and when the file is binary --
   *  a binary response's body is an envelope, never the file. */
  text: string
  ok: boolean
  status: number
  /** The backend's verdict for the bytes THIS read saw. */
  binary: boolean
  /** The body is a prefix: the gateway cut the read at its character cap. */
  truncated: boolean
  /** The body is not the file as written: the credential pass rewrote it. */
  redacted: boolean
  /** The body is not the file as written: the bytes were not valid UTF-8 and
   *  the decode substituted replacement characters (`X-Lossy-Decode`). */
  lossy: boolean
  /** The refusal's machine `code` from a failed read's JSON body, when it has one. */
  code?: string
}

/** The sentence a failed (non-404) read is reported with. A network path the
 *  gateway will not open (`unc_path_refused`) says why and what to do; any
 *  other failure names its HTTP status. */
export function fileReadFailureMessage(filePath: string, r: Pick<FileReadResult, 'status' | 'code'>): string {
  if (r.code === 'unc_path_refused') return i18nT('pages.chatPage.could_not_read_unc_path', { path: filePath })
  return i18nT('pages.chatPage.could_not_read_file_reason', { path: filePath, reason: i18nT('pages.chatPage.http_status', { status: r.status }) })
}

async function failureCode(res: Response): Promise<string | undefined> {
  try {
    const body: unknown = await res.json()
    const code = (body as { code?: unknown } | null)?.code
    return typeof code === 'string' ? code : undefined
  } catch {
    return undefined
  }
}

/** Why a read handed over less than the file as written. */
export type PartialCause = 'truncated' | 'redacted' | 'lossy'

/** The verdict a tab carries as `partial`: the cause when a read handed over
 *  less than the file as written, `false` when it is whole -- so a copy of a
 *  deleted file is never offered under the file's own name as if whole, and
 *  the panel can say which cause it was. One function for every caller that
 *  stamps a tab, so no site can forget a header the gateway adds. When more
 *  than one applies, the cut is named: a redaction tag or a replacement
 *  character shows in the text, a cut does not. */
export function partialReadCause(r: Pick<FileReadResult, 'truncated' | 'redacted' | 'lossy'>): PartialCause | false {
  return r.truncated ? 'truncated' : r.redacted ? 'redacted' : r.lossy ? 'lossy' : false
}

/** How long a read of one path stays fresh. Shared by every caller of the key
 *  below, so a restored tab, a chip click and a cold-tab hydration of the same
 *  file inside this window are one request, not three. */
export const FILE_READ_STALE_MS = 10_000

/** The shared cache key. Never spell `['file-read', path]` by hand. */
export function fileReadQueryKey(filePath: string): readonly [string, string] {
  return ['file-read', filePath]
}

/** Read a file for a panel tab. Never throws for an HTTP status -- `ok` carries
 *  it, so each caller decides what a 404 means for its own surface. A transport
 *  failure still rejects. */
export async function fetchFileRead(filePath: string, signal?: AbortSignal, slot?: string | null): Promise<FileReadResult> {
  const url = fileReadUrl(filePath, slot)
  const init = signal ? { signal } : undefined
  const res = await sendWhileSessionLoads(url, init, () => fetch(url, init))
  const binary = res.headers.get('X-File-Binary') === 'true'
  return {
    text: res.ok && !binary ? await res.text() : '',
    ok: res.ok,
    status: res.status,
    binary,
    truncated: res.headers.get('X-Truncated') === 'true',
    redacted: res.headers.get('X-Redacted') === 'true',
    lossy: res.headers.get('X-Lossy-Decode') === 'true',
    ...(res.ok ? {} : { code: await failureCode(res) }),
  }
}
