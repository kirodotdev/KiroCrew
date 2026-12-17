/**
 * Why the gateway refused an app's UI file, when the refusal is its startup
 * approval no longer covering the file (409 `app_startup_approval_required`,
 * `routes_static.handle_app_ui_file`).
 *
 * A failed `import()` carries no HTTP status, only the browser's bare
 * "Failed to fetch dynamically imported module", so a host asks for the same
 * path once more and reads the refusal's body. Its `remedy` names the
 * `kirocrew app startup <name>` and `--revoke` commands that clear it.
 *
 * Resolves to the refusal's `reason` and `remedy` ('' when it carries neither),
 * or null for any other answer. Bounded by `timeoutMs`, body included: the host
 * shows nothing until this settles, so a stalled answer must fall back to the
 * import's own error.
 */
export async function appStartupRefusal(path: string, timeoutMs = 3000): Promise<string | null> {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeoutMs)
  try {
    const res = await fetch(path, { cache: 'no-store', signal: ctrl.signal })
    if (res.status !== 409) return null
    const body = (await res.json()) as { code?: unknown; reason?: unknown; remedy?: unknown }
    if (body?.code !== 'app_startup_approval_required') return null
    return [body.reason, body.remedy].filter((s): s is string => typeof s === 'string' && !!s).join(' ')
  } catch {
    // Any other outcome (offline, timed out, a non-JSON body) keeps the import's own error.
    return null
  } finally {
    clearTimeout(timer)
  }
}
