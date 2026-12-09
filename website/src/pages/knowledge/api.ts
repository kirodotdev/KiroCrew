import { apiTransport } from '../../api/apiTransport'
import { attachReport, recordError, requestPath } from '../../utils/errorReport'

/** A failed knowledge request; `code` is the server's machine-readable reason, when it sent one. */
export class KnowledgeApiError extends Error {
  code?: string
  constructor(message: string, code?: string) {
    super(message)
    this.name = 'KnowledgeApiError'
    this.code = code
  }
}

export async function knowledgeApi<T>(path: string, opts?: RequestInit): Promise<T> {
  const r = await apiTransport.request(`/api/knowledge${path}`, opts)
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    let code: string | undefined
    try {
      const body = await r.json()
      if (body?.error) msg = body.error
      if (typeof body?.code === 'string') code = body.code
    } catch { /* non-JSON body — keep status line */ }
    // A gateway call that failed: journaled like the api client's, with the report pinned.
    throw attachReport(new KnowledgeApiError(msg, code), recordError({ source: 'api', message: msg, status: r.status, code, endpoint: requestPath(`/api/knowledge${path}`) }))
  }
  return r.json()
}
