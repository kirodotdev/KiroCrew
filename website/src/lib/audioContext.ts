/**
 * Close *ctx*, if there is one, with nothing left unhandled. Closing a context
 * that another path already closed rejects, and a teardown that reaches it then
 * has nothing to report.
 */
export function closeContext(ctx: AudioContext | null | undefined): void {
  if (!ctx) return
  try {
    void Promise.resolve(ctx.close()).catch(() => { /* closed already */ })
  } catch {
    /* closed already */
  }
}
